<script setup lang="ts">
/**
 * 完整专业工作台（Vue 版）。
 *
 * 取代原先 iframe 内嵌原版 Web UI 的方式：模块清单与参数 schema 全部来自
 * 原引擎 `/api/modules`，表单由 schema 动态渲染，提交走 `/api/v1/modules/{id}/run`。
 */
import { computed, onMounted, ref } from 'vue';
import {
  AlertCircle,
  Loader2,
  RefreshCw,
  Search,
  Sparkles,
  ListVideo,
} from 'lucide-vue-next';
import type { ModuleBrief } from '@/types/legacy';
import { legacyApi } from '@/services/legacy-api';
import { useAppStore } from '@/stores/app-state';
import ModuleForm from '@/components/modules/ModuleForm.vue';

const appStore = useAppStore();

const modules = ref<ModuleBrief[]>([]);
const loading = ref(false);
const error = ref<string | null>(null);
const selectedId = ref<string>('');
const activeCat = ref<string>('all');
const keyword = ref('');

const CAT_LABELS: Record<string, string> = {
  cut: '剪辑混剪',
  mix: '剪辑混剪',
  transcode: '转码压缩',
  image: '图文封面',
  audio: '音频文案',
  aivideo: 'AI 生视频',
  ai: 'AI 生视频',
};

function catLabel(cat: string): string {
  return CAT_LABELS[cat] ?? cat ?? '其他';
}

const categories = computed(() => {
  const counts = new Map<string, number>();
  for (const item of modules.value) {
    const key = item.cat || 'other';
    counts.set(key, (counts.get(key) ?? 0) + 1);
  }
  return Array.from(counts.entries()).map(([key, count]) => ({
    key,
    label: catLabel(key),
    count,
  }));
});

const filtered = computed(() => {
  const kw = keyword.value.trim().toLowerCase();
  return modules.value.filter((item) => {
    if (activeCat.value !== 'all' && (item.cat || 'other') !== activeCat.value) return false;
    if (!kw) return true;
    const haystack = [item.name, item.desc, item.id, ...(item.tags ?? [])]
      .join(' ')
      .toLowerCase();
    return haystack.includes(kw);
  });
});

const selected = computed<ModuleBrief | null>(
  () => modules.value.find((item) => item.id === selectedId.value) ?? null
);

async function load() {
  loading.value = true;
  error.value = null;
  try {
    const res = await legacyApi.listModules();
    modules.value = res.modules ?? [];
    if (modules.value.length > 0) {
      const stillThere = modules.value.some((m) => m.id === selectedId.value);
      if (!stillThere) selectedId.value = modules.value[0].id;
    }
  } catch (err) {
    error.value = (err as Error).message;
    modules.value = [];
  } finally {
    loading.value = false;
  }
}

function onSubmitted(jobId: string) {
  console.info('[Workbench] 任务已提交:', jobId);
}

function goJobs() {
  appStore.currentView = 'jobs';
}

onMounted(load);
</script>

<template>
  <div class="workbench">
    <header class="wb-head">
      <div class="head-left">
        <div class="head-icon">
          <Sparkles :size="18" />
        </div>
        <div>
          <h2 class="head-title">完整专业工作台</h2>
          <p class="head-sub">
            原版全部模块与参数组，由原引擎 schema 直接驱动 · 共
            {{ modules.length }} 个模块
          </p>
        </div>
      </div>
      <div class="head-right">
        <button type="button" class="ghost-btn" @click="goJobs">
          <ListVideo :size="14" />
          <span>出片监视器</span>
        </button>
        <button type="button" class="ghost-btn" :disabled="loading" @click="load">
          <RefreshCw :size="14" :class="{ spin: loading }" />
          <span>刷新</span>
        </button>
      </div>
    </header>

    <div v-if="error" class="state-box error">
      <AlertCircle :size="18" />
      <div>
        <p class="state-title">模块清单加载失败</p>
        <p class="state-desc">{{ error }}</p>
      </div>
      <button type="button" class="ghost-btn" @click="load">重试</button>
    </div>

    <div v-else-if="loading && modules.length === 0" class="state-box">
      <Loader2 :size="18" class="spin" />
      <p class="state-desc">正在读取原引擎模块清单…</p>
    </div>

    <div v-else-if="modules.length === 0" class="state-box">
      <AlertCircle :size="18" />
      <div>
        <p class="state-title">没有可用模块</p>
        <p class="state-desc">原引擎可能尚未就绪，请检查启动日志后重试。</p>
      </div>
    </div>

    <div v-else class="wb-body">
      <aside class="module-pane">
        <div class="search-row">
          <Search :size="14" class="search-icon" />
          <input v-model="keyword" type="text" class="search-input" placeholder="搜索模块 / 标签" />
        </div>

        <div class="cat-row">
          <button
            type="button"
            class="cat-chip"
            :class="{ active: activeCat === 'all' }"
            @click="activeCat = 'all'"
          >
            全部 {{ modules.length }}
          </button>
          <button
            v-for="cat in categories"
            :key="cat.key"
            type="button"
            class="cat-chip"
            :class="{ active: activeCat === cat.key }"
            @click="activeCat = cat.key"
          >
            {{ cat.label }} {{ cat.count }}
          </button>
        </div>

        <ul class="module-list">
          <li
            v-for="item in filtered"
            :key="item.id"
            class="module-item"
            :class="{ active: item.id === selectedId }"
            @click="selectedId = item.id"
          >
            <div class="item-main">
              <span class="item-name">{{ item.name }}</span>
              <span class="item-cat">{{ catLabel(item.cat) }}</span>
            </div>
            <p class="item-desc">{{ item.desc }}</p>
            <div class="item-meta">
              <span>{{ item.group_count }} 组</span>
              <span>{{ item.field_count }} 项参数</span>
            </div>
          </li>
          <li v-if="filtered.length === 0" class="empty-hint">没有匹配的模块</li>
        </ul>
      </aside>

      <section class="form-pane">
        <ModuleForm
          v-if="selected"
          :key="selected.id"
          :module="selected"
          @submitted="onSubmitted"
        />
        <div v-else class="state-box">
          <p class="state-desc">从左侧选择一个模块开始配置</p>
        </div>
      </section>
    </div>
  </div>
</template>

<style scoped>
.workbench {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  gap: 12px;
}

.wb-head {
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
  width: 36px;
  height: 36px;
  color: var(--primary);
  background: var(--primary-light);
  border: 1px solid var(--primary-border);
  border-radius: var(--radius-md);
  flex-shrink: 0;
}

.head-title {
  margin: 0;
  font-size: 17px;
  font-weight: 700;
  color: var(--text-hero);
}

.head-sub {
  margin: 2px 0 0;
  font-size: 12px;
  color: var(--text-sub);
}

.head-right {
  display: flex;
  gap: 8px;
  flex-shrink: 0;
}

.ghost-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 7px 12px;
  font-size: 12.5px;
  color: var(--text-body);
  background: var(--surface-card);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  cursor: pointer;
  transition: all 0.15s;
  font-family: inherit;
}

.ghost-btn:hover:not(:disabled) {
  border-color: var(--primary-border);
  color: var(--primary);
}

.ghost-btn:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.wb-body {
  display: grid;
  grid-template-columns: minmax(260px, 320px) 1fr;
  gap: 12px;
  flex: 1;
  min-height: 0;
}

.module-pane {
  display: flex;
  flex-direction: column;
  min-height: 0;
  gap: 10px;
  padding: 12px;
  background: var(--surface-card);
  border: 1px solid var(--border);
  border-radius: var(--radius-card);
  box-shadow: var(--shadow-sm);
}

.search-row {
  position: relative;
  display: flex;
  align-items: center;
}

.search-icon {
  position: absolute;
  left: 9px;
  color: var(--text-muted);
  pointer-events: none;
}

.search-input {
  width: 100%;
  padding: 8px 10px 8px 28px;
  font-size: 12.5px;
  color: var(--text-body);
  background: var(--surface-alt);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  outline: none;
  font-family: inherit;
}

.search-input:focus {
  border-color: var(--border-focus);
  box-shadow: 0 0 0 3px var(--border-glow);
}

.cat-row {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}

.cat-chip {
  padding: 4px 9px;
  font-size: 11.5px;
  color: var(--text-sub);
  background: var(--surface-alt);
  border: 1px solid var(--border);
  border-radius: var(--radius-pill);
  cursor: pointer;
  transition: all 0.15s;
  font-family: inherit;
}

.cat-chip:hover {
  color: var(--text-title);
  border-color: var(--primary-border);
}

.cat-chip.active {
  color: var(--primary-text);
  background: var(--primary-light);
  border-color: var(--primary);
  font-weight: 600;
}

.module-list {
  list-style: none;
  margin: 0;
  padding: 0;
  overflow-y: auto;
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.module-item {
  padding: 9px 10px;
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-sm);
  cursor: pointer;
  transition: all 0.15s;
  background: var(--surface-alt);
}

.module-item:hover {
  border-color: var(--primary-border);
  background: var(--hover-bg);
}

.module-item.active {
  border-color: var(--primary);
  background: var(--primary-light);
}

.item-main {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.item-name {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-title);
}

.item-cat {
  font-size: 10.5px;
  color: var(--text-muted);
  white-space: nowrap;
}

.item-desc {
  margin: 3px 0 0;
  font-size: 11.5px;
  line-height: 1.5;
  color: var(--text-sub);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.item-meta {
  display: flex;
  gap: 10px;
  margin-top: 5px;
  font-size: 10.5px;
  color: var(--text-muted);
}

.empty-hint {
  padding: 16px 8px;
  text-align: center;
  font-size: 12px;
  color: var(--text-muted);
}

.form-pane {
  min-height: 0;
  min-width: 0;
  display: flex;
  flex-direction: column;
}

.state-box {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 16px;
  background: var(--surface-card);
  border: 1px solid var(--border);
  border-radius: var(--radius-card);
  color: var(--text-sub);
  flex: 1;
  justify-content: center;
}

.state-box.error {
  color: var(--danger-text);
  background: var(--danger-light);
  border-color: var(--danger-border);
  flex: 0 0 auto;
  justify-content: flex-start;
}

.state-title {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
}

.state-desc {
  margin: 2px 0 0;
  font-size: 12px;
  color: var(--text-sub);
}

.spin {
  animation: spin 0.9s linear infinite;
}

@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}

@media (max-width: 1080px) {
  .wb-body {
    grid-template-columns: 1fr;
    grid-template-rows: minmax(180px, 34%) 1fr;
  }
}
</style>
