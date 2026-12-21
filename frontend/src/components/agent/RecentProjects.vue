<script setup lang="ts">
import { onActivated, onMounted, ref } from 'vue';
import RedrawnArrow from '@/components/common/RedrawnArrow.vue';
import StackedFrameThumb from '@/components/common/StackedFrameThumb.vue';
import { projectSpaceApi } from '@/services/project-space-api';
import type { ProjectSpaceRecord } from '@/services/agent-session-api';
import { useAppStore } from '@/stores/app-state';
import { useProjectSpaceStore } from '@/stores/project-space-store';

const app = useAppStore();
const store = useProjectSpaceStore();
const projects = ref<ProjectSpaceRecord[]>([]);
const error = ref('');
const loading = ref(false);
const litSessionId = ref('');

async function load() {
  if (loading.value) return;
  loading.value = true;
  error.value = '';
  try {
    projects.value = (await projectSpaceApi.list('', false, 6)).projects;
  } catch (cause) {
    error.value = (cause as Error).message;
  } finally {
    loading.value = false;
  }
}

async function open(item: ProjectSpaceRecord) {
  await store.open(item.session_id);
  if (store.selected?.session_id === item.session_id) app.currentView = 'projects';
  else error.value = store.error;
}

onMounted(() => { void load(); });
onActivated(() => { void load(); });
</script>

<template>
  <section class="recent-projects" data-testid="recent-projects">
    <header>
      <h2>最近作品</h2>
      <button type="button" @click="store.resetSelection(); app.currentView = 'projects'">
        全部作品<RedrawnArrow :size="12" />
      </button>
    </header>
    <p v-if="loading" role="status">正在读取最近作品…</p>
    <p v-else-if="error" role="status">最近作品读取失败。<button @click="load">重新读取</button></p>
    <p v-else-if="!projects.length">开始创作后，可在这里续做作品。</p>
    <ul v-else @pointerleave="litSessionId = ''">
      <li v-for="item in projects" :key="item.session_id">
        <button
          :data-testid="`recent-project-${item.session_id}`"
          @click="open(item)"
          @pointerenter="litSessionId = item.session_id"
          @focus="litSessionId = item.session_id"
          @blur="litSessionId = litSessionId === item.session_id ? '' : litSessionId"
        >
          <StackedFrameThumb
            :active="litSessionId === item.session_id"
            :count="Math.max(3, Math.min(6, item.summary.asset_count || 4))"
          />
          <span class="recent-meta">
            <strong>{{ item.title }}</strong>
            <small>{{ item.summary.kind }} · {{ item.summary.asset_count }} 项素材</small>
          </span>
          <RedrawnArrow :size="12" class="recent-arrow" />
        </button>
      </li>
    </ul>
  </section>
</template>

<style scoped>
.recent-projects { margin-top: 28px; padding-top: 20px; border-top: 1px solid var(--border); }
header { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
h2 { font-size: 15px; font-weight: 600; color: var(--text-title); }
button { display: inline-flex; align-items: center; gap: 6px; border: 0; background: transparent; color: var(--text-sub); font: inherit; font-size: 12px; cursor: pointer; transition: color var(--dur-fast) var(--ease-ui); }
button:hover { color: var(--text-hero); }
p { font-size: 12px; color: var(--text-sub); margin-top: 10px; }
ul { list-style: none; margin-top: 10px; display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0 20px; }
li { min-width: 0; border-bottom: 1px solid var(--border-subtle); }
li button { display: flex; align-items: center; width: 100%; padding: 11px 4px; text-align: left; gap: 10px; border-radius: var(--radius-sm); }
.recent-meta { display: grid; gap: 2px; flex: 1; min-width: 0; }
strong { max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: 500; color: var(--text-title); font-size: 12.5px; }
small { font-size: 11px; color: var(--text-muted); }
.recent-arrow { margin-left: auto; color: var(--text-muted); }
li button:hover .recent-arrow { color: var(--text-title); }
button:focus-visible { outline: 2px solid var(--brand); outline-offset: 2px; }
@media (max-width: 650px) { ul { grid-template-columns: 1fr; } }
</style>
