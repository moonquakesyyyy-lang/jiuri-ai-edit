<script setup lang="ts">
/**
 * 配置存储浏览器（原引擎 Store）。
 *
 * 左栏 store 索引（含条目数）｜中栏条目列表 + 新建｜右栏 JSON 值编辑器 + 版本历史。
 *
 * 保存走乐观并发：基线 revision 优先取 `storeGet.revision`，原引擎未透传时回落到
 * 历史最新版本号（原引擎的 revision 就是历史栈顶 `v`）；冲突时展示服务端 revision
 * 与值，可载入服务端版本或强制覆盖（不带 revision）。
 *
 * 密钥形字段（token/key/secret/passwd 或以 _id 结尾）后端已脱敏为 `***`，
 * 本页只做展示，不做还原。
 */
import { computed, onMounted, ref } from 'vue';
import {
  AlertCircle,
  Database,
  FileJson,
  History,
  Loader2,
  Plus,
  RefreshCw,
  RotateCcw,
  Save,
  Trash2,
} from 'lucide-vue-next';
import type { StoreVersion } from '@/types/legacy';
import { legacyApi } from '@/services/legacy-api';
import { useAppStore } from '@/stores/app-state';

const appStore = useAppStore();

/* ---------------- 左栏：store 索引 ---------------- */
const stores = ref<Record<string, string[]>>({});
const selectedStore = ref('');
const storesLoading = ref(false);
const storesError = ref<string | null>(null);

/* ---------------- 中栏：条目 ---------------- */
const items = ref<string[]>([]);
const selectedItem = ref('');
const itemsLoading = ref(false);
const itemsError = ref<string | null>(null);
const newItemName = ref('');
const creating = ref(false);
const createError = ref<string | null>(null);

/* ---------------- 右栏：编辑器 ---------------- */
const editorText = ref('');
const savedText = ref('');
const valueLoading = ref(false);
const valueError = ref<string | null>(null);
const saving = ref(false);
const deleting = ref(false);
const parseError = ref<string | null>(null);
const saveError = ref<string | null>(null);

/* 乐观并发基线：服务端当前 revision，未知为 null */
const baseRevision = ref<number | null>(null);
const conflict = ref<{ currentRevision: number | null; serverValue: unknown } | null>(null);

/* ---------------- 版本历史 ---------------- */
const versions = ref<StoreVersion[]>([]);
const historyLoading = ref(false);
const historyError = ref<string | null>(null);
const restoringVersion = ref<number | null>(null);

/* 竞态令牌：切换 store/item 后丢弃过期响应 */
let loadToken = 0;

const dirty = computed(() => editorText.value !== savedText.value);

const storeList = computed(() =>
  Object.entries(stores.value).map(([name, names]) => ({ name, count: names.length }))
);

const historyDesc = computed(() => [...versions.value].sort((a, b) => b.v - a.v));

function messageOf(err: unknown): string {
  if (err instanceof Error && err.message) return err.message;
  if (typeof err === 'string' && err) return err;
  return '未知错误';
}

function stringifyValue(value: unknown): string {
  try {
    const text = JSON.stringify(value, null, 2);
    return typeof text === 'string' ? text : String(value);
  } catch {
    return String(value);
  }
}

function topVersion(list: StoreVersion[]): number | null {
  let top = 0;
  for (const entry of list) {
    if (typeof entry.v === 'number' && entry.v > top) top = entry.v;
  }
  return top > 0 ? top : null;
}

function formatTs(ts: string | undefined): string {
  if (!ts) return '时间未记录';
  const date = new Date(ts);
  return Number.isNaN(date.getTime()) ? ts : date.toLocaleString('zh-CN', { hour12: false });
}

function resetEditor(): void {
  loadToken += 1;
  editorText.value = '';
  savedText.value = '';
  versions.value = [];
  baseRevision.value = null;
  conflict.value = null;
  parseError.value = null;
  saveError.value = null;
  valueError.value = null;
  historyError.value = null;
  restoringVersion.value = null;
}

function confirmDiscard(): boolean {
  if (!dirty.value) return true;
  return window.confirm('当前条目有未保存的修改，切换后将丢失。确定继续吗？');
}

/* ---------------- 加载 ---------------- */

async function loadStores(): Promise<void> {
  storesLoading.value = true;
  storesError.value = null;
  try {
    const res = await legacyApi.listStores();
    stores.value = res.stores ?? {};
    const names = Object.keys(stores.value);
    if (names.length === 0) {
      selectedStore.value = '';
      selectedItem.value = '';
      items.value = [];
      resetEditor();
      return;
    }
    if (!selectedStore.value || !names.includes(selectedStore.value)) {
      selectedStore.value = names[0];
      selectedItem.value = '';
      resetEditor();
    }
    await loadItems(selectedStore.value);
  } catch (err) {
    const msg = messageOf(err);
    storesError.value = msg;
    appStore.addToast({ type: 'error', title: '存储索引加载失败', message: msg });
  } finally {
    storesLoading.value = false;
  }
}

async function loadItems(name: string): Promise<void> {
  itemsLoading.value = true;
  itemsError.value = null;
  try {
    const res = await legacyApi.storeNames(name);
    const names = res.names ?? [];
    items.value = names;
    stores.value = { ...stores.value, [name]: names };
    if (selectedItem.value && !names.includes(selectedItem.value)) {
      selectedItem.value = '';
      resetEditor();
    }
  } catch (err) {
    itemsError.value = messageOf(err);
    items.value = [];
  } finally {
    itemsLoading.value = false;
  }
}

async function loadValue(): Promise<void> {
  const store = selectedStore.value;
  const item = selectedItem.value;
  if (!store || !item) {
    resetEditor();
    return;
  }
  const token = ++loadToken;
  valueLoading.value = true;
  valueError.value = null;
  conflict.value = null;
  parseError.value = null;
  saveError.value = null;
  try {
    const [itemRes, historyRes] = await Promise.all([
      legacyApi.storeGet(store, item),
      legacyApi.storeHistory(store, item).catch(() => null),
    ]);
    if (token !== loadToken) return;
    const text = stringifyValue(itemRes.value);
    editorText.value = text;
    savedText.value = text;
    const list = historyRes?.versions ?? [];
    versions.value = list;
    historyError.value = historyRes ? null : '历史版本读取失败';
    baseRevision.value =
      typeof itemRes.revision === 'number' ? itemRes.revision : topVersion(list);
  } catch (err) {
    if (token !== loadToken) return;
    const msg = messageOf(err);
    valueError.value = msg;
    editorText.value = '';
    savedText.value = '';
    appStore.addToast({ type: 'error', title: '条目读取失败', message: msg });
  } finally {
    if (token === loadToken) valueLoading.value = false;
  }
}

async function loadHistory(): Promise<void> {
  const store = selectedStore.value;
  const item = selectedItem.value;
  if (!store || !item) {
    versions.value = [];
    return;
  }
  historyLoading.value = true;
  historyError.value = null;
  try {
    const res = await legacyApi.storeHistory(store, item);
    versions.value = res.versions ?? [];
    const top = topVersion(versions.value);
    if (top !== null) baseRevision.value = top;
  } catch (err) {
    historyError.value = messageOf(err);
    versions.value = [];
  } finally {
    historyLoading.value = false;
  }
}

/* ---------------- 选择 ---------------- */

async function selectStore(name: string): Promise<void> {
  if (name === selectedStore.value) return;
  if (!confirmDiscard()) return;
  selectedStore.value = name;
  selectedItem.value = '';
  createError.value = null;
  resetEditor();
  await loadItems(name);
}

async function selectItem(item: string): Promise<void> {
  if (item === selectedItem.value) return;
  if (!confirmDiscard()) return;
  selectedItem.value = item;
  resetEditor();
  await loadValue();
}

/** 手动重新读取：等同于放弃本地草稿回到服务端值，先确认。 */
async function reload(): Promise<void> {
  if (!confirmDiscard()) return;
  await loadValue();
}

/* ---------------- 保存 ---------------- */

function parseEditor(): { ok: true; value: unknown } | { ok: false } {
  try {
    const value: unknown = JSON.parse(editorText.value);
    parseError.value = null;
    return { ok: true, value };
  } catch (err) {
    parseError.value = `JSON 解析失败：${messageOf(err)}`;
    return { ok: false };
  }
}

async function putValue(
  value: unknown,
  text: string,
  expectedRevision: number | null
): Promise<void> {
  const store = selectedStore.value;
  const item = selectedItem.value;
  const res = await legacyApi.storePut(store, item, value, expectedRevision ?? undefined);
  // 保存期间用户可能已切走：只在仍停留在同一条目时回写编辑器状态
  const stillCurrent = store === selectedStore.value && item === selectedItem.value;
  if (res.conflict) {
    if (stillCurrent) {
      conflict.value = {
        currentRevision: res.current_revision,
        serverValue: res.server_value,
      };
    }
    appStore.addToast({
      type: 'warning',
      title: '保存冲突',
      message: '服务端已更新，请选择处理方式',
    });
    return;
  }
  if (stillCurrent) {
    savedText.value = text;
    conflict.value = null;
    baseRevision.value = res.version ?? expectedRevision;
    if (res.versioned || versions.value.length > 0) {
      await loadHistory();
    }
  }
  appStore.addToast({ type: 'success', title: '已保存', message: `${store} / ${item}` });
}

async function save(): Promise<void> {
  if (!selectedStore.value || !selectedItem.value || saving.value) return;
  const store = selectedStore.value;
  const item = selectedItem.value;
  const text = editorText.value;
  const parsed = parseEditor();
  if (!parsed.ok) return;
  saving.value = true;
  saveError.value = null;
  conflict.value = null;
  try {
    await putValue(parsed.value, text, baseRevision.value);
  } catch (err) {
    await handleSaveFailure(err, store, item);
  } finally {
    saving.value = false;
  }
}

async function forceSave(): Promise<void> {
  if (!selectedStore.value || !selectedItem.value || saving.value) return;
  const text = editorText.value;
  const parsed = parseEditor();
  if (!parsed.ok) return;
  saving.value = true;
  saveError.value = null;
  try {
    await putValue(parsed.value, text, null);
  } catch (err) {
    const msg = messageOf(err);
    saveError.value = msg;
    appStore.addToast({ type: 'error', title: '强制保存失败', message: msg });
  } finally {
    saving.value = false;
  }
}

function isConflictFailure(err: unknown): boolean {
  if (typeof err === 'object' && err !== null && 'status' in err) {
    const status = (err as { status?: unknown }).status;
    if (status === 409) return true;
  }
  return /conflict|冲突/i.test(messageOf(err));
}

async function handleSaveFailure(err: unknown, store: string, item: string): Promise<void> {
  const msg = messageOf(err);
  const stillCurrent = store === selectedStore.value && item === selectedItem.value;
  if (isConflictFailure(err)) {
    if (stillCurrent) await loadConflictFromServer();
    appStore.addToast({
      type: 'warning',
      title: '保存冲突',
      message: '服务端已更新，请选择处理方式',
    });
    return;
  }
  if (stillCurrent) saveError.value = msg;
  appStore.addToast({ type: 'error', title: '保存失败', message: msg });
}

/** 冲突以错误形式返回时（409 未透传 body），回读服务端值补齐冲突面板。 */
async function loadConflictFromServer(): Promise<void> {
  const store = selectedStore.value;
  const item = selectedItem.value;
  if (!store || !item) return;
  try {
    const [itemRes, historyRes] = await Promise.all([
      legacyApi.storeGet(store, item),
      legacyApi.storeHistory(store, item).catch(() => null),
    ]);
    conflict.value = {
      currentRevision:
        typeof itemRes.revision === 'number'
          ? itemRes.revision
          : topVersion(historyRes?.versions ?? []),
      serverValue: itemRes.value,
    };
  } catch (err) {
    saveError.value = messageOf(err);
  }
}

function useServerValue(): void {
  if (!conflict.value) return;
  const text = stringifyValue(conflict.value.serverValue);
  editorText.value = text;
  savedText.value = text;
  baseRevision.value = conflict.value.currentRevision;
  conflict.value = null;
  parseError.value = null;
  appStore.addToast({
    type: 'info',
    title: '已载入服务器版本',
    message: '本地草稿已丢弃',
  });
}

/* ---------------- 历史与删除 ---------------- */

async function restore(version: number): Promise<void> {
  if (!selectedStore.value || !selectedItem.value || restoringVersion.value !== null) return;
  if (!window.confirm(`回滚到版本 v${version}？当前内容会被覆盖。`)) return;
  restoringVersion.value = version;
  historyError.value = null;
  try {
    const res = await legacyApi.storeRestore(selectedStore.value, selectedItem.value, version);
    if (!res.ok) {
      historyError.value = '回滚未生效，请重试';
      return;
    }
    appStore.addToast({ type: 'success', title: `已回滚到 v${version}` });
    await loadValue();
  } catch (err) {
    const msg = messageOf(err);
    historyError.value = msg;
    appStore.addToast({ type: 'error', title: '回滚失败', message: msg });
  } finally {
    restoringVersion.value = null;
  }
}

async function deleteItem(): Promise<void> {
  const store = selectedStore.value;
  const item = selectedItem.value;
  if (!store || !item || deleting.value) return;
  if (!window.confirm(`确定删除条目「${item}」吗？删除后不可恢复。`)) return;
  deleting.value = true;
  try {
    await legacyApi.storeDelete(store, item);
    appStore.addToast({ type: 'success', title: '条目已删除', message: `${store} / ${item}` });
    selectedItem.value = '';
    resetEditor();
    await loadItems(store);
  } catch (err) {
    const msg = messageOf(err);
    saveError.value = msg;
    appStore.addToast({ type: 'error', title: '删除失败', message: msg });
  } finally {
    deleting.value = false;
  }
}

async function createItem(): Promise<void> {
  const store = selectedStore.value;
  const name = newItemName.value.trim();
  if (!store || creating.value) return;
  if (!name) {
    createError.value = '请输入条目名称';
    return;
  }
  if (items.value.includes(name)) {
    createError.value = `条目「${name}」已存在`;
    return;
  }
  if (!confirmDiscard()) return;
  creating.value = true;
  createError.value = null;
  try {
    await legacyApi.storePut(store, name, {});
    newItemName.value = '';
    selectedItem.value = '';
    resetEditor();
    await loadItems(store);
    await selectItem(name);
    appStore.addToast({ type: 'success', title: '条目已创建', message: `${store} / ${name}` });
  } catch (err) {
    const msg = messageOf(err);
    createError.value = msg;
    appStore.addToast({ type: 'error', title: '新建条目失败', message: msg });
  } finally {
    creating.value = false;
  }
}

onMounted(() => {
  void loadStores();
});
</script>

<template>
  <div class="stores-view">
    <header class="view-head">
      <div class="head-left">
        <div class="head-icon"><Database :size="17" /></div>
        <div class="head-text">
          <h2 class="head-title">配置存储</h2>
          <p class="head-sub">原引擎 Store 条目浏览、JSON 编辑与版本回滚</p>
        </div>
      </div>
      <button type="button" class="btn" :disabled="storesLoading" @click="loadStores">
        <RefreshCw :size="13" :class="{ spin: storesLoading }" />
        <span>刷新索引</span>
      </button>
    </header>

    <div class="stores-body">
      <!-- 左栏：store 列表 -->
      <aside class="pane">
        <div class="pane-head">
          <Database :size="13" class="pane-icon" />
          <span class="pane-title">存储</span>
          <span class="pane-count">{{ storeList.length }}</span>
        </div>

        <div v-if="storesLoading" class="state-line">
          <Loader2 :size="13" class="spin" />
          <span>加载存储索引…</span>
        </div>
        <div v-else-if="storesError" class="error-bar">
          <AlertCircle :size="13" />
          <span class="error-text">{{ storesError }}</span>
          <button type="button" class="link-btn" @click="loadStores">重试</button>
        </div>
        <p v-else-if="storeList.length === 0" class="empty-hint">暂无配置存储</p>
        <ul v-else class="list">
          <li
            v-for="entry in storeList"
            :key="entry.name"
            class="list-item"
            :class="{ active: entry.name === selectedStore }"
            :title="entry.name"
            @click="selectStore(entry.name)"
          >
            <span class="item-label">{{ entry.name }}</span>
            <span class="item-count">{{ entry.count }}</span>
          </li>
        </ul>
      </aside>

      <!-- 中栏：条目列表 -->
      <section class="pane">
        <div class="pane-head">
          <FileJson :size="13" class="pane-icon" />
          <span class="pane-title">条目</span>
          <span class="pane-count">{{ items.length }}</span>
        </div>

        <div class="create-row">
          <input
            v-model="newItemName"
            class="text-input"
            type="text"
            placeholder="新建条目名称"
            :disabled="!selectedStore || creating"
            @keyup.enter="createItem"
          />
          <button
            type="button"
            class="btn btn-primary"
            :disabled="!selectedStore || creating || !newItemName.trim()"
            @click="createItem"
          >
            <Loader2 v-if="creating" :size="13" class="spin" />
            <Plus v-else :size="13" />
            <span>新建</span>
          </button>
        </div>
        <p v-if="createError" class="inline-error">{{ createError }}</p>

        <p v-if="!selectedStore" class="empty-hint">请先选择左侧存储</p>
        <div v-else-if="itemsLoading" class="state-line">
          <Loader2 :size="13" class="spin" />
          <span>加载条目…</span>
        </div>
        <div v-else-if="itemsError" class="error-bar">
          <AlertCircle :size="13" />
          <span class="error-text">{{ itemsError }}</span>
          <button type="button" class="link-btn" @click="loadItems(selectedStore)">重试</button>
        </div>
        <p v-else-if="items.length === 0" class="empty-hint">该存储暂无条目，可在上方新建</p>
        <ul v-else class="list">
          <li
            v-for="item in items"
            :key="item"
            class="list-item"
            :class="{ active: item === selectedItem }"
            :title="item"
            @click="selectItem(item)"
          >
            <span class="item-label">{{ item }}</span>
          </li>
        </ul>
      </section>

      <!-- 右栏：值编辑器 -->
      <section class="pane editor-pane">
        <div class="pane-head">
          <span class="pane-title">{{ selectedItem || '值编辑器' }}</span>
          <span v-if="selectedItem" class="pane-path">{{ selectedStore }} / {{ selectedItem }}</span>
          <span v-if="dirty" class="pane-flag">未保存</span>
        </div>

        <p v-if="!selectedItem" class="empty-hint tall">请选择中间栏的条目以编辑其 JSON 值</p>
        <div v-else-if="valueLoading" class="state-line">
          <Loader2 :size="13" class="spin" />
          <span>读取条目值…</span>
        </div>
        <div v-else-if="valueError" class="error-bar">
          <AlertCircle :size="13" />
          <span class="error-text">{{ valueError }}</span>
          <button type="button" class="link-btn" @click="loadValue">重试</button>
        </div>

        <template v-else>
          <p class="secret-note">密钥字段由后端脱敏，保存时留空表示不修改</p>

          <div v-if="conflict" class="conflict-bar">
            <div class="conflict-head">
              <AlertCircle :size="13" />
              <span>保存冲突：服务端当前 revision 为 {{ conflict.currentRevision ?? '未知' }}</span>
            </div>
            <pre class="conflict-value">{{ stringifyValue(conflict.serverValue) }}</pre>
            <div class="conflict-actions">
              <button type="button" class="btn" @click="useServerValue">
                用服务器版本覆盖编辑器
              </button>
              <button type="button" class="btn btn-warning" :disabled="saving" @click="forceSave">
                <Loader2 v-if="saving" :size="13" class="spin" />
                <span>强制保存（不带 revision）</span>
              </button>
            </div>
          </div>

          <div v-if="parseError" class="error-bar">
            <AlertCircle :size="13" />
            <span class="error-text">{{ parseError }}</span>
          </div>
          <div v-if="saveError" class="error-bar">
            <AlertCircle :size="13" />
            <span class="error-text">{{ saveError }}</span>
          </div>

          <textarea v-model="editorText" class="json-editor" spellcheck="false"></textarea>

          <div class="toolbar">
            <span class="toolbar-state" :class="{ dirty }">
              {{ dirty ? '未保存修改' : '已与服务端同步' }}
            </span>
            <div class="toolbar-actions">
              <button
                type="button"
                class="btn"
                :disabled="saving || valueLoading"
                @click="reload"
              >
                <RefreshCw :size="13" :class="{ spin: valueLoading }" />
                <span>重新读取</span>
              </button>
              <button
                type="button"
                class="btn btn-danger"
                :disabled="saving || deleting"
                @click="deleteItem"
              >
                <Loader2 v-if="deleting" :size="13" class="spin" />
                <Trash2 v-else :size="13" />
                <span>删除条目</span>
              </button>
              <button
                type="button"
                class="btn btn-primary"
                :disabled="saving || !dirty"
                @click="save"
              >
                <Loader2 v-if="saving" :size="13" class="spin" />
                <Save v-else :size="13" />
                <span>{{ saving ? '保存中…' : '保存' }}</span>
              </button>
            </div>
          </div>

          <div class="history-block">
            <div class="history-head">
              <History :size="13" class="pane-icon" />
              <span class="pane-title">历史版本</span>
              <span class="pane-count">{{ versions.length }}</span>
              <button
                type="button"
                class="link-btn"
                :disabled="historyLoading"
                @click="loadHistory"
              >
                <RefreshCw :size="12" :class="{ spin: historyLoading }" />
                <span>刷新</span>
              </button>
            </div>

            <div v-if="historyLoading" class="state-line">
              <Loader2 :size="13" class="spin" />
              <span>加载历史…</span>
            </div>
            <div v-else-if="historyError" class="error-bar">
              <AlertCircle :size="13" />
              <span class="error-text">{{ historyError }}</span>
            </div>
            <p v-else-if="versions.length === 0" class="empty-hint">
              暂无历史版本（该存储可能未启用版本控制）
            </p>
            <ul v-else class="history-list">
              <li v-for="ver in historyDesc" :key="ver.v" class="history-item">
                <span class="version-tag">v{{ ver.v }}</span>
                <span class="version-ts">{{ formatTs(ver.ts) }}</span>
                <button
                  type="button"
                  class="btn btn-small"
                  :disabled="restoringVersion !== null || saving"
                  @click="restore(ver.v)"
                >
                  <Loader2 v-if="restoringVersion === ver.v" :size="12" class="spin" />
                  <RotateCcw v-else :size="12" />
                  <span>回滚到此版本</span>
                </button>
              </li>
            </ul>
          </div>
        </template>
      </section>
    </div>
  </div>
</template>

<style scoped>
.stores-view {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  gap: 12px;
}

/* ---------------- 顶部 ---------------- */
.view-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-shrink: 0;
}

.head-left {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.head-icon {
  display: grid;
  place-items: center;
  width: 34px;
  height: 34px;
  flex-shrink: 0;
  color: var(--primary);
  background: var(--primary-light);
  border: 1px solid var(--primary-border);
  border-radius: var(--radius-md);
}

.head-text {
  min-width: 0;
}

.head-title {
  margin: 0;
  font-size: 16px;
  font-weight: 700;
  color: var(--text-hero);
}

.head-sub {
  margin: 2px 0 0;
  font-size: 12px;
  color: var(--text-sub);
}

/* ---------------- 三栏 ---------------- */
.stores-body {
  display: grid;
  grid-template-columns: 200px 220px 1fr;
  gap: 12px;
  flex: 1;
  min-height: 0;
}

.pane {
  background: var(--surface-card);
  border: 1px solid var(--border);
  border-radius: var(--radius-card);
  box-shadow: var(--shadow-sm);
  padding: 12px;
  display: flex;
  flex-direction: column;
  min-height: 0;
  min-width: 0;
  gap: 10px;
}

.editor-pane {
  overflow: hidden;
}

.pane-head {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
  min-height: 20px;
}

.pane-icon {
  flex-shrink: 0;
  color: var(--primary);
}

.pane-title {
  font-size: 12.5px;
  font-weight: 700;
  color: var(--text-title);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.pane-count {
  margin-left: auto;
  flex-shrink: 0;
  padding: 1px 7px;
  font-size: 10.5px;
  color: var(--text-muted);
  background: var(--surface-alt);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-pill);
}

.pane-path {
  margin-left: auto;
  max-width: 58%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 11px;
  color: var(--text-muted);
}

.pane-flag {
  flex-shrink: 0;
  padding: 1px 7px;
  font-size: 10.5px;
  font-weight: 600;
  color: var(--warning-text);
  background: var(--warning-light);
  border: 1px solid var(--warning-border);
  border-radius: var(--radius-pill);
}

/* ---------------- 列表 ---------------- */
.list {
  list-style: none;
  margin: 0;
  padding: 0;
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.list-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 7px 9px;
  font-size: 12.5px;
  color: var(--text-body);
  background: var(--surface-alt);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-sm);
  cursor: pointer;
  transition: all 0.15s;
}

.list-item:hover {
  background: var(--hover-bg);
  border-color: var(--border-light);
}

.list-item.active {
  background: var(--primary-light);
  border-color: var(--primary);
  color: var(--primary-text);
  font-weight: 600;
}

.item-label {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.item-count {
  flex-shrink: 0;
  padding: 0 6px;
  font-size: 10.5px;
  color: var(--text-muted);
  background: var(--surface-card);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-pill);
}

.list-item.active .item-count {
  color: var(--primary-text);
  border-color: var(--primary-border);
}

/* ---------------- 新建 ---------------- */
.create-row {
  display: flex;
  gap: 6px;
  flex-shrink: 0;
}

.text-input {
  flex: 1;
  min-width: 0;
  padding: 8px 10px;
  font-size: 13px;
  background: var(--surface-alt);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  color: var(--text-body);
  font-family: inherit;
  outline: none;
}

.text-input:focus {
  border-color: var(--border-focus);
  box-shadow: 0 0 0 3px var(--border-glow);
}

.text-input::placeholder {
  color: var(--text-muted);
}

.text-input:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.inline-error {
  margin: 0;
  font-size: 11px;
  color: var(--danger-text);
}

/* ---------------- 按钮 ---------------- */
.btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  padding: 7px 11px;
  font-size: 12.5px;
  font-weight: 500;
  font-family: inherit;
  white-space: nowrap;
  color: var(--text-body);
  background: var(--surface-alt);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  cursor: pointer;
  transition: all 0.15s;
}

.btn:hover:not(:disabled) {
  border-color: var(--primary-border);
  color: var(--primary);
}

.btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.btn-primary {
  color: var(--surface-elevated);
  background: var(--primary);
  border-color: var(--primary);
}

.btn-primary:hover:not(:disabled) {
  color: var(--surface-elevated);
  background: var(--primary-hover);
  border-color: var(--primary-hover);
}

.btn-danger {
  color: var(--danger-text);
  background: var(--danger-light);
  border-color: var(--danger-border);
}

.btn-danger:hover:not(:disabled) {
  color: var(--surface-elevated);
  background: var(--danger);
  border-color: var(--danger);
}

.btn-warning {
  color: var(--warning-text);
  background: var(--warning-light);
  border-color: var(--warning-border);
}

.btn-warning:hover:not(:disabled) {
  color: var(--surface-elevated);
  background: var(--warning);
  border-color: var(--warning);
}

.btn-small {
  padding: 4px 8px;
  font-size: 11.5px;
}

.link-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  flex-shrink: 0;
  padding: 2px 4px;
  font-size: 11.5px;
  font-family: inherit;
  color: var(--primary);
  background: none;
  border: none;
  cursor: pointer;
}

.link-btn:hover:not(:disabled) {
  color: var(--primary-hover);
  text-decoration: underline;
}

.link-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.error-bar .link-btn {
  color: var(--danger-text);
}

/* ---------------- 状态 ---------------- */
.state-line {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 10px 2px;
  font-size: 11.5px;
  color: var(--text-muted);
}

.empty-hint {
  margin: 0;
  padding: 14px 6px;
  text-align: center;
  font-size: 11.5px;
  color: var(--text-muted);
}

.empty-hint.tall {
  flex: 1;
  display: grid;
  place-items: center;
}

.error-bar {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
  padding: 7px 9px;
  font-size: 11.5px;
  color: var(--danger-text);
  background: var(--danger-light);
  border: 1px solid var(--danger-border);
  border-radius: var(--radius-sm);
}

.error-text {
  flex: 1;
  min-width: 0;
  word-break: break-word;
}

/* ---------------- 编辑器 ---------------- */
.secret-note {
  margin: 0;
  flex-shrink: 0;
  padding: 6px 9px;
  font-size: 11px;
  color: var(--info-text);
  background: var(--info-light);
  border: 1px solid var(--info-border);
  border-radius: var(--radius-sm);
}

.json-editor {
  flex: 1;
  min-height: 120px;
  width: 100%;
  padding: 10px 12px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12.5px;
  line-height: 1.6;
  color: var(--text-body);
  background: var(--surface-alt);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  outline: none;
  resize: none;
  white-space: pre;
  overflow: auto;
  tab-size: 2;
}

.json-editor:focus {
  border-color: var(--border-focus);
  box-shadow: 0 0 0 3px var(--border-glow);
}

.toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
  flex-shrink: 0;
}

.toolbar-state {
  font-size: 11px;
  color: var(--text-muted);
}

.toolbar-state.dirty {
  font-weight: 600;
  color: var(--warning-text);
}

.toolbar-actions {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}

/* ---------------- 冲突 ---------------- */
.conflict-bar {
  display: flex;
  flex-direction: column;
  gap: 8px;
  flex-shrink: 0;
  padding: 10px;
  background: var(--warning-light);
  border: 1px solid var(--warning-border);
  border-radius: var(--radius-sm);
}

.conflict-head {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  font-weight: 600;
  color: var(--warning-text);
}

.conflict-value {
  margin: 0;
  max-height: 120px;
  overflow: auto;
  padding: 8px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 11.5px;
  line-height: 1.5;
  color: var(--text-body);
  background: var(--surface-card);
  border: 1px solid var(--warning-border);
  border-radius: var(--radius-sm);
  white-space: pre-wrap;
  word-break: break-all;
}

.conflict-actions {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}

/* ---------------- 历史 ---------------- */
.history-block {
  display: flex;
  flex-direction: column;
  gap: 6px;
  flex-shrink: 0;
  min-height: 0;
  max-height: 190px;
  padding-top: 8px;
  border-top: 1px solid var(--border-subtle);
}

.history-head {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.history-list {
  list-style: none;
  margin: 0;
  padding: 0;
  min-height: 0;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.history-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 5px 8px;
  font-size: 11.5px;
  background: var(--surface-alt);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-sm);
}

.version-tag {
  flex-shrink: 0;
  padding: 1px 7px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 11px;
  font-weight: 700;
  color: var(--primary-text);
  background: var(--primary-light);
  border: 1px solid var(--primary-border);
  border-radius: var(--radius-pill);
}

.version-ts {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-muted);
}

/* ---------------- 动效 ---------------- */
.spin {
  animation: stores-spin 0.9s linear infinite;
}

@keyframes stores-spin {
  to {
    transform: rotate(360deg);
  }
}
</style>
