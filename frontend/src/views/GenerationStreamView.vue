<script setup lang="ts">
import { computed, nextTick, onActivated, onBeforeUnmount, onMounted, ref } from 'vue';
import {
  Check,
  Download,
  ImagePlus,
  MessageSquarePlus,
  PanelsTopLeft,
  Pencil,
  Sparkles,
  Trash2,
  X,
} from 'lucide-vue-next';
import UnifiedComposer from '@/components/generation-stream/UnifiedComposer.vue';
import GenerationRecordCard from '@/components/generation-stream/GenerationRecordCard.vue';
import SendToCanvasDialog from '@/components/generation-stream/SendToCanvasDialog.vue';
import { generationStreamApi, resolveStreamMediaUrl } from '@/services/generation-stream-api';
import { taskGateway } from '@/services/task-gateway';
import { useGenerationComposerStore } from '@/stores/generation-composer-store';
import { useAppStore } from '@/stores/app-state';
import { useAgentSessionStore } from '@/stores/agent-session-store';
import { useCreationHandoffStore } from '@/stores/creation-handoff-store';
import type {
  GenerationConversation,
  GenerationRecord,
  PluginJobOutput,
  SendToCanvasItem,
  UploadedRefMedia,
} from '@/types/generation-stream';

const appStore = useAppStore();
const sessionStore = useAgentSessionStore();
const handoffStore = useCreationHandoffStore();
const composerStore = useGenerationComposerStore();

const conversations = ref<GenerationConversation[]>([]);
const activeConv = ref<GenerationConversation | null>(null);
const records = ref<GenerationRecord[]>([]);
const activeConvId = ref('');
let selectionSeq = 0;
const loadingList = ref(false);
const loadingRecords = ref(false);
const submitting = ref(false);
const viewError = ref('');

const editingConvId = ref('');
const editingTitle = ref('');

const streamScrollEl = ref<HTMLElement | null>(null);
const composerRef = ref<InstanceType<typeof UnifiedComposer> | null>(null);

// 发送到画布弹窗
const sendDialogOpen = ref(false);
const sendItems = ref<SendToCanvasItem[]>([]);

// 图片灯箱原生 dialog
const lightboxDialogEl = ref<HTMLDialogElement | null>(null);
const lightboxData = ref<{ url: string; output: PluginJobOutput; record: GenerationRecord } | null>(null);

// 实时计时与轻量轮询
const nowMs = ref(Date.now());
let pollTimer: number | null = null;
let tickTimer: number | null = null;

const hasActiveJobs = computed(() =>
  records.value.some((r) => r.jobs.some((j) => j.status === 'queued' || j.status === 'running')) ||
  conversations.value.some((c) => c.active_jobs > 0),
);

function startPollingIfNeeded() {
  if (hasActiveJobs.value) {
    if (pollTimer === null) {
      pollTimer = window.setInterval(() => {
        void syncActiveState();
      }, 1200);
    }
    if (tickTimer === null) {
      tickTimer = window.setInterval(() => {
        nowMs.value = Date.now();
      }, 1000);
    }
  } else {
    stopPolling();
  }
}

function selectConversation(convId: string): number {
  selectionSeq += 1;
  activeConvId.value = convId;
  composerStore.activeConversationId = convId;
  return selectionSeq;
}

function isCurrentSelection(seq: number, convId: string): boolean {
  return seq === selectionSeq && activeConvId.value === convId && composerStore.activeConversationId === convId;
}

function stopPolling() {
  if (pollTimer !== null) {
    window.clearInterval(pollTimer);
    pollTimer = null;
  }
  if (tickTimer !== null) {
    window.clearInterval(tickTimer);
    tickTimer = null;
  }
}

async function syncActiveState() {
  const seq = selectionSeq;
  const convId = activeConvId.value;
  try {
    if (convId) {
      const res = await generationStreamApi.listRecords(convId);
      if (isCurrentSelection(seq, convId) && res.conversation.conversation_id === convId) {
        activeConv.value = res.conversation;
        records.value = res.records;
      }
    }
    const listRes = await generationStreamApi.listConversations();
    conversations.value = listRes.conversations;
  } catch {
    // 单次轮询偶发失败不弹打断提示
  } finally {
    startPollingIfNeeded();
  }
}

async function loadConversations() {
  loadingList.value = true;
  try {
    const res = await generationStreamApi.listConversations();
    conversations.value = res.conversations;
  } catch (err) {
    viewError.value = (err as Error).message || '读取对话列表失败';
  } finally {
    loadingList.value = false;
  }
}

async function openConversation(convId: string) {
  const seq = selectConversation(convId);
  viewError.value = '';
  if (!convId) {
    activeConv.value = null;
    records.value = [];
    loadingRecords.value = false;
    startPollingIfNeeded();
    return;
  }
  loadingRecords.value = true;
  try {
    const res = await generationStreamApi.listRecords(convId);
    if (!isCurrentSelection(seq, convId) || res.conversation.conversation_id !== convId) return;
    activeConv.value = res.conversation;
    records.value = res.records;
    await scrollToBottom();
  } catch (err) {
    if (isCurrentSelection(seq, convId)) {
      viewError.value = (err as Error).message || '读取对话记录失败';
    }
  } finally {
    if (isCurrentSelection(seq, convId)) {
      loadingRecords.value = false;
      startPollingIfNeeded();
    }
  }
}

async function scrollToBottom() {
  await nextTick();
  const el = streamScrollEl.value;
  if (el) {
    el.scrollTop = el.scrollHeight;
  }
}

function startNewConversation() {
  selectConversation('');
  activeConv.value = null;
  records.value = [];
  loadingRecords.value = false;
  viewError.value = '';
  composerRef.value?.focusInput();
}

async function submitCurrentComposer() {
  if (submitting.value) return;
  viewError.value = '';
  let payload;
  try {
    payload = composerStore.buildSubmitPayload();
  } catch (err) {
    viewError.value = (err as Error).message;
    return;
  }
  submitting.value = true;
  const targetConv = composerStore.activeConversationId || 'new';
  const submitSeq = selectionSeq;
  const submitSelectionId = targetConv === 'new' ? '' : targetConv;
  try {
    const res = await taskGateway.submitDirectGeneration({
      conversationId: targetConv,
      ...payload,
    });
    if (targetConv !== 'new' && res.conversation.conversation_id !== targetConv) return;
    const stillOnSubmitTarget = targetConv === 'new'
      ? isCurrentSelection(submitSeq, '')
      : isCurrentSelection(submitSeq, targetConv);
    if (!stillOnSubmitTarget) return;
    if (targetConv === 'new') selectConversation(res.conversation.conversation_id);
    activeConv.value = res.conversation;
    if (targetConv === 'new') {
      records.value = [res.record];
    } else if (!records.value.some((r) => r.record_id === res.record.record_id)) {
      records.value = [...records.value, res.record];
    }
    composerStore.clearPromptAndRefs();
    await loadConversations();
    await scrollToBottom();
    startPollingIfNeeded();
  } catch (err) {
    if (isCurrentSelection(submitSeq, submitSelectionId)) {
      viewError.value = (err as Error).message || '提交生成失败';
    }
  } finally {
    submitting.value = false;
  }
}

function handleUseReference(refMedia: UploadedRefMedia) {
  composerStore.addReferenceMedia(refMedia);
  composerRef.value?.focusInput();
  appStore.addToast({ type: 'info', title: '已加入参考素材', message: refMedia.file_name, duration: 2200 });
}

function handleReEdit(record: GenerationRecord) {
  composerStore.restoreFromRecord(record);
  composerRef.value?.focusInput();
}

async function handleRegenerate(record: GenerationRecord) {
  if (submitting.value) return;
  const seq = selectionSeq;
  const selectedConvId = activeConvId.value;
  if (record.conversation_id !== selectedConvId) return;
  submitting.value = true;
  viewError.value = '';
  try {
    const uiParams = record.input?._ui_params || {};
    const refs = {
      images: Array.isArray(record.input?.images) ? record.input.images : [],
      videos: Array.isArray(record.input?.videos) ? record.input.videos : [],
      audios: Array.isArray(record.input?.audios) ? record.input.audios : [],
    };
    const res = await taskGateway.submitDirectGeneration({
      conversationId: record.conversation_id,
      model_key: record.model_key,
      prompt: record.prompt,
      params: uiParams,
      references: refs,
      count: record.count,
    });
    if (!isCurrentSelection(seq, selectedConvId) || res.conversation.conversation_id !== selectedConvId) return;
    records.value = [...records.value, res.record];
    await loadConversations();
    await scrollToBottom();
    startPollingIfNeeded();
  } catch (err) {
    if (isCurrentSelection(seq, selectedConvId)) {
      viewError.value = (err as Error).message || '再次生成失败';
    }
  } finally {
    submitting.value = false;
  }
}

async function handleRetryJob(jobId: string) {
  const seq = selectionSeq;
  const selectedConvId = activeConvId.value;
  viewError.value = '';
  try {
    const res = await taskGateway.retryDirectJob(jobId);
    if (!isCurrentSelection(seq, selectedConvId) || res.conversation.conversation_id !== selectedConvId) return;
    records.value = [...records.value, res.record];
    await scrollToBottom();
    startPollingIfNeeded();
  } catch (err) {
    if (isCurrentSelection(seq, selectedConvId)) {
      viewError.value = (err as Error).message || '重试任务失败';
    }
  }
}

async function handleCancelJob(jobId: string) {
  try {
    await taskGateway.cancelDirectJob(jobId);
    await syncActiveState();
  } catch (err) {
    viewError.value = (err as Error).message || '取消任务失败';
  }
}

async function handleDeleteRecord(recordId: string) {
  try {
    await generationStreamApi.deleteRecord(recordId);
    records.value = records.value.filter((r) => r.record_id !== recordId);
    await loadConversations();
  } catch (err) {
    viewError.value = (err as Error).message || '删除记录失败';
  }
}

function beginRename(conv: GenerationConversation) {
  editingConvId.value = conv.conversation_id;
  editingTitle.value = conv.title;
}

async function commitRename(convId: string) {
  const next = editingTitle.value.trim();
  editingConvId.value = '';
  if (!next) return;
  try {
    await generationStreamApi.renameConversation(convId, next);
    conversations.value = conversations.value.map((c) =>
      c.conversation_id === convId ? { ...c, title: next } : c,
    );
    if (activeConv.value?.conversation_id === convId) {
      activeConv.value = { ...activeConv.value, title: next };
    }
  } catch (err) {
    viewError.value = (err as Error).message || '重命名失败';
  }
}

async function handleDeleteConversation(convId: string) {
  try {
    await generationStreamApi.deleteConversation(convId);
    conversations.value = conversations.value.filter((c) => c.conversation_id !== convId);
    if (composerStore.activeConversationId === convId) {
      startNewConversation();
    }
  } catch (err) {
    viewError.value = (err as Error).message || '删除对话失败';
  }
}

function openSendDialog(items: SendToCanvasItem[]) {
  sendItems.value = items;
  sendDialogOpen.value = true;
}

async function handleSentToCanvas(res: { session_id: string; canvas_id: string; revision: number; node_ids: string[] }) {
  appStore.addToast({
    type: 'success',
    title: '已发送到创作画布',
    message: `已添加 ${res.node_ids.length} 个节点（画布 v${res.revision}），正在打开画布`,
    duration: 3200,
  });
  try {
    await sessionStore.openProject(res.session_id, 'agent');
    handoffStore.conversationOpen = false;
    handoffStore.creationMode = 'canvas';
    appStore.currentView = 'creation-home';
  } catch {
    // 切换画布失败时保留当前页，数据已落库
  }
}

async function openLightbox(payload: { url: string; output: PluginJobOutput; record: GenerationRecord }) {
  lightboxData.value = payload;
  await nextTick();
  const el = lightboxDialogEl.value;
  if (el && !el.open) {
    if (typeof el.showModal === 'function') el.showModal();
    else el.setAttribute('open', 'true');
  }
}

function closeLightbox() {
  const el = lightboxDialogEl.value;
  if (el?.open) {
    if (typeof el.close === 'function') el.close();
    else el.removeAttribute('open');
  }
  lightboxData.value = null;
}

function openModelSettings() {
  appStore.currentView = 'settings';
}

onMounted(async () => {
  await Promise.all([composerStore.refreshModels(true), loadConversations()]);
  if (composerStore.activeConversationId) {
    await openConversation(composerStore.activeConversationId);
  }
});

onActivated(() => {
  void composerStore.refreshModels(true);
  void loadConversations();
  startPollingIfNeeded();
});

onBeforeUnmount(() => {
  stopPolling();
});
</script>

<template>
  <div class="gs-page" data-testid="generation-stream-view">
    <!-- 左侧极简对话栏 -->
    <aside class="gs-sidebar" aria-label="生成对话历史">
      <div class="gs-side-head">
        <h2>快速生成</h2>
        <button
          type="button"
          class="gs-new-btn"
          data-testid="gs-new-conversation"
          title="新建对话"
          @click="startNewConversation"
        >
          <MessageSquarePlus :size="15" aria-hidden="true" />
          <span>新建</span>
        </button>
      </div>

      <div class="gs-conv-list">
        <p v-if="loadingList && !conversations.length" class="gs-side-empty">加载中…</p>
        <p v-else-if="!conversations.length" class="gs-side-empty">暂无历史对话</p>
        <div
          v-for="conv in conversations"
          :key="conv.conversation_id"
          class="gs-conv-row"
          :class="{ active: composerStore.activeConversationId === conv.conversation_id }"
          :data-testid="`gs-conv-${conv.conversation_id}`"
        >
          <template v-if="editingConvId === conv.conversation_id">
            <input
              v-model="editingTitle"
              type="text"
              class="gs-rename-input"
              maxlength="80"
              @keydown.enter="commitRename(conv.conversation_id)"
              @keydown.esc="editingConvId = ''"
            />
            <button
              type="button"
              class="gs-icon-btn"
              aria-label="保存名称"
              @click="commitRename(conv.conversation_id)"
            >
              <Check :size="13" aria-hidden="true" />
            </button>
          </template>
          <template v-else>
            <button
              type="button"
              class="gs-conv-btn"
              @click="openConversation(conv.conversation_id)"
            >
              <span v-if="conv.active_jobs > 0" class="gs-active-dot" aria-label="有生成中任务" />
              <span class="gs-conv-title">{{ conv.title }}</span>
              <span class="gs-conv-count">{{ conv.record_count }}</span>
            </button>
            <div class="gs-conv-ops">
              <button
                type="button"
                class="gs-icon-btn"
                title="重命名"
                aria-label="重命名对话"
                @click="beginRename(conv)"
              >
                <Pencil :size="12" aria-hidden="true" />
              </button>
              <button
                type="button"
                class="gs-icon-btn gs-icon-danger"
                title="删除"
                aria-label="删除对话"
                @click="handleDeleteConversation(conv.conversation_id)"
              >
                <Trash2 :size="12" aria-hidden="true" />
              </button>
            </div>
          </template>
        </div>
      </div>
    </aside>

    <!-- 右侧主内容区 -->
    <section class="gs-main">
      <!-- 空对话欢迎态：居中大输入卡 -->
      <div v-if="!composerStore.activeConversationId" class="gs-empty-stage">
        <div class="gs-hero">
          <div class="gs-hero-badge">
            <Sparkles :size="15" aria-hidden="true" />
            <span>多模型插件直出</span>
          </div>
          <h1>今天想生成什么？</h1>
        </div>
        <div class="gs-page-composer">
          <UnifiedComposer
            ref="composerRef"
            placement="page"
            :submitting="submitting"
            @submit="submitCurrentComposer"
            @open-settings="openModelSettings"
          />
          <p v-if="viewError" class="gs-error" role="alert" data-testid="gs-error">{{ viewError }}</p>
        </div>
      </div>

      <!-- 有记录对话流态：顶部标题 + 中间记录流 + 底部吸附输入卡 -->
      <template v-else>
        <header class="gs-stream-head">
          <h3 data-testid="gs-active-title">{{ activeConv?.title || '生成记录' }}</h3>
          <span v-if="activeConv" class="gs-stream-count">{{ records.length }} 条记录</span>
        </header>

        <div ref="streamScrollEl" class="gs-stream-scroll">
          <p v-if="loadingRecords && !records.length" class="gs-stream-empty">加载记录中…</p>
          <p v-else-if="!records.length" class="gs-stream-empty">暂无生成记录，在下方输入提示词开始。</p>
          <div class="gs-record-list">
            <GenerationRecordCard
              v-for="rec in records"
              :key="rec.record_id"
              :record="rec"
              :now-ms="nowMs"
              @use-reference="handleUseReference"
              @re-edit="handleReEdit"
              @regenerate="handleRegenerate"
              @send-to-canvas="openSendDialog"
              @retry-job="handleRetryJob"
              @cancel-job="handleCancelJob"
              @delete-record="handleDeleteRecord"
              @preview-image="openLightbox"
            />
          </div>
        </div>

        <div class="gs-dock-wrap">
          <p v-if="viewError" class="gs-error" role="alert" data-testid="gs-error">{{ viewError }}</p>
          <UnifiedComposer
            ref="composerRef"
            placement="dock"
            :submitting="submitting"
            @submit="submitCurrentComposer"
            @open-settings="openModelSettings"
          />
        </div>
      </template>
    </section>

    <!-- 发到画布原生弹窗 -->
    <SendToCanvasDialog
      :open="sendDialogOpen"
      :items="sendItems"
      @close="sendDialogOpen = false"
      @sent="handleSentToCanvas"
    />

    <!-- 图片灯箱原生 dialog -->
    <dialog ref="lightboxDialogEl" class="ch-dialog gs-lightbox" @cancel.prevent="closeLightbox">
      <div v-if="lightboxData" class="gs-lb-shell">
        <div class="gs-lb-bar">
          <span>{{ lightboxData.record.model_label }}</span>
          <div class="gs-lb-actions">
            <button
              v-if="lightboxData.output.media_id"
              type="button"
              class="gs-lb-btn"
              @click="
                handleUseReference({
                  media_id: lightboxData.output.media_id!,
                  media_type: 'image',
                  mime: lightboxData.output.mime || 'image/png',
                  file_name: lightboxData.output.file_name || 'image.png',
                  size_bytes: lightboxData.output.size_bytes || 0,
                  url: lightboxData.output.url || '',
                });
                closeLightbox();
              "
            >
              <ImagePlus :size="14" aria-hidden="true" />用作参考
            </button>
            <button
              type="button"
              class="gs-lb-btn"
              @click="
                openSendDialog([
                  {
                    media_id: lightboxData.output.media_id,
                    kind: 'image',
                    prompt: lightboxData.record.prompt,
                    model_label: lightboxData.record.model_label,
                    url: lightboxData.output.url,
                  },
                ]);
                closeLightbox();
              "
            >
              <PanelsTopLeft :size="14" aria-hidden="true" />发到画布
            </button>
            <a
              v-if="lightboxData.output.download_url"
              :href="resolveStreamMediaUrl(lightboxData.output.download_url)"
              :download="lightboxData.output.file_name || 'image.png'"
              class="gs-lb-btn"
            >
              <Download :size="14" aria-hidden="true" />下载
            </a>
            <button type="button" class="gs-lb-close" aria-label="关闭大图" @click="closeLightbox">
              <X :size="16" aria-hidden="true" />
            </button>
          </div>
        </div>
        <img :src="lightboxData.url" :alt="lightboxData.record.prompt || '生成大图'" class="gs-lb-img" />
      </div>
    </dialog>
  </div>
</template>

<style scoped>
.gs-page {
  display: grid;
  grid-template-columns: 244px minmax(0, 1fr);
  gap: 16px;
  height: calc(100vh - 96px);
  min-height: 540px;
  max-width: 1440px;
  width: 100%;
  margin: 0 auto;
}

.gs-sidebar {
  display: flex;
  flex-direction: column;
  min-height: 0;
  border-radius: 16px;
  border: 1px solid rgba(15, 23, 42, 0.08);
  background: rgba(255, 255, 255, 0.85);
  padding: 12px 10px;
}
.gs-side-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 2px 4px 10px;
  border-bottom: 1px solid rgba(15, 23, 42, 0.06);
}
.gs-side-head h2 {
  margin: 0;
  font-size: 14px;
  font-weight: 650;
  color: #0f172a;
}
.gs-new-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 28px;
  padding: 0 9px;
  border-radius: 8px;
  border: 1px solid rgba(15, 23, 42, 0.1);
  background: #ffffff;
  color: #0f172a;
  font: inherit;
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color 140ms ease-out, scale 140ms ease-out;
}
.gs-new-btn:hover { background: #f1f5f9; }
.gs-new-btn:active { scale: 0.96; }

.gs-conv-list {
  flex: 1;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 3px;
  margin-top: 8px;
}
.gs-side-empty {
  margin: 24px 0;
  text-align: center;
  font-size: 12px;
  color: #94a3b8;
}
.gs-conv-row {
  display: flex;
  align-items: center;
  gap: 4px;
  padding: 2px 4px;
  border-radius: 9px;
  transition: background-color 120ms ease-out;
}
.gs-conv-row:hover { background: #f1f5f9; }
.gs-conv-row.active { background: #e2e8f0; }

.gs-conv-btn {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 4px;
  border: 0;
  background: transparent;
  color: #0f172a;
  font: inherit;
  font-size: 12.5px;
  text-align: left;
  cursor: pointer;
}
.gs-active-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #10b981;
  box-shadow: 0 0 0 3px rgba(16, 185, 129, 0.22);
  flex-shrink: 0;
}
.gs-conv-title {
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.gs-conv-count {
  font-size: 10.5px;
  color: #64748b;
  font-variant-numeric: tabular-nums;
}
.gs-conv-ops {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  opacity: 0;
  transition: opacity 130ms ease-out;
}
.gs-conv-row:hover .gs-conv-ops,
.gs-conv-row:focus-within .gs-conv-ops {
  opacity: 1;
}
@media (hover: none) {
  .gs-conv-ops { opacity: 1; }
}
.gs-icon-btn {
  width: 22px;
  height: 22px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: #64748b;
  display: grid;
  place-items: center;
  cursor: pointer;
}
.gs-icon-btn:hover { background: rgba(15, 23, 42, 0.08); color: #0f172a; }
.gs-icon-danger:hover { background: #fee2e2; color: #dc2626; }
.gs-rename-input {
  flex: 1;
  min-width: 0;
  height: 26px;
  padding: 0 6px;
  border-radius: 6px;
  border: 1px solid #2563eb;
  font: inherit;
  font-size: 12px;
}

.gs-main {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
}

.gs-empty-stage {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 20px;
  padding: 20px;
}
.gs-hero {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 10px;
  text-align: center;
}
.gs-hero-badge {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 12px;
  border-radius: 999px;
  border: 1px solid rgba(15, 23, 42, 0.08);
  background: #ffffff;
  font-size: 12px;
  font-weight: 500;
  color: #334155;
}
.gs-hero h1 {
  margin: 0;
  font-size: 28px;
  font-weight: 650;
  letter-spacing: -0.02em;
  color: #0f172a;
}
.gs-page-composer {
  width: min(820px, 100%);
}

.gs-stream-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 4px 4px 12px;
  border-bottom: 1px solid rgba(15, 23, 42, 0.07);
}
.gs-stream-head h3 {
  margin: 0;
  font-size: 15px;
  font-weight: 650;
  color: #0f172a;
}
.gs-stream-count {
  font-size: 12px;
  color: #64748b;
}

.gs-stream-scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 14px 4px 18px;
}
.gs-stream-empty {
  text-align: center;
  color: #94a3b8;
  font-size: 13px;
  margin-top: 48px;
}
.gs-record-list {
  display: flex;
  flex-direction: column;
  gap: 14px;
  max-width: 920px;
  margin: 0 auto;
}

.gs-dock-wrap {
  padding-top: 10px;
  max-width: 920px;
  width: 100%;
  margin: 0 auto;
}
.gs-error {
  margin: 0 0 8px;
  font-size: 12.5px;
  color: #dc2626;
}

.gs-lightbox {
  max-width: 92vw;
  max-height: 92vh;
  padding: 0;
  border: 0;
  border-radius: 16px;
  background: #0f172a;
  color: #ffffff;
  overflow: hidden;
}
.gs-lb-shell { display: flex; flex-direction: column; max-height: 90vh; }
.gs-lb-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 14px;
  background: rgba(15, 23, 42, 0.92);
  font-size: 13px;
}
.gs-lb-actions { display: flex; align-items: center; gap: 6px; }
.gs-lb-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 28px;
  padding: 0 10px;
  border-radius: 8px;
  border: 1px solid rgba(255, 255, 255, 0.16);
  background: rgba(255, 255, 255, 0.08);
  color: #ffffff;
  font: inherit;
  font-size: 12px;
  text-decoration: none;
  cursor: pointer;
}
.gs-lb-btn:hover { background: rgba(255, 255, 255, 0.18); }
.gs-lb-close {
  width: 28px;
  height: 28px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: #cbd5e1;
  display: grid;
  place-items: center;
  cursor: pointer;
}
.gs-lb-close:hover { background: rgba(255, 255, 255, 0.12); color: #ffffff; }
.gs-lb-img {
  max-width: 88vw;
  max-height: calc(90vh - 52px);
  object-fit: contain;
  display: block;
}

@media (max-width: 860px) {
  .gs-page { grid-template-columns: 1fr; height: auto; }
  .gs-sidebar { max-height: 180px; }
}
</style>
