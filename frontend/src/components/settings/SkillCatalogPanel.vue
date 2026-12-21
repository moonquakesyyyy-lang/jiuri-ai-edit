<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import { skillCatalogApi } from '../../services/skill-catalog-api';
import type { SkillEntry, SkillRunBinding } from '../../types/skill-catalog';

const entries = ref<SkillEntry[]>([]);
const selected = ref<string | null>(null);
const revision = ref(1);
const title = ref('');
const content = ref('');
const savedContent = ref<{ skill_id: string; title: string; revision: number; content: string } | null>(null);
const displayedVersionContent = ref('');
const baselineTitle = ref('');
const baselineContent = ref('');
const baseRevision = ref(0);
const busy = ref(false);
const loading = ref(false);
const error = ref('');
const saveConflict = ref(false);
const conflictRefreshed = ref(false);
const feedback = ref('');
const readFailure = ref(false);
const retryTarget = ref<'list' | 'version'>('list');
const runs = ref<SkillRunBinding[]>([]);
const runSessionId = ref('');
const newSkill = ref(false);
const entry = computed(() => entries.value.find(item => item.skill_id === selected.value));
const savedEntry = computed(() => savedContent.value
  ? entries.value.find(item => item.skill_id === savedContent.value?.skill_id) : undefined);
const dirty = computed(() => !!selected.value && !!entry.value &&
  (title.value !== baselineTitle.value || content.value !== baselineContent.value));

async function load() {
  loading.value = true;
  error.value = '';
  readFailure.value = false;
  try {
    entries.value = (await skillCatalogApi.list()).skills;
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : '技能读取失败';
    readFailure.value = true;
    retryTarget.value = 'list';
    throw failure;
  } finally { loading.value = false; }
}

async function perform(action: () => Promise<void>) {
  if (busy.value) return;
  busy.value = true;
  error.value = '';
  saveConflict.value = false;
  feedback.value = '';
  try { await action(); }
  catch (failure) {
    error.value = failure instanceof Error ? failure.message : '技能操作失败';
    if (error.value.includes('读取')) readFailure.value = true;
  }
  finally { busy.value = false; }
}

function create() {
  if (dirty.value && !window.confirm('当前技能有未保存的修改，放弃这些修改并新建技能吗？')) return;
  selected.value = null;
  title.value = '';
  content.value = '';
  baselineTitle.value = '';
  baselineContent.value = '';
  baseRevision.value = 0;
  savedContent.value = null;
  newSkill.value = true;
  feedback.value = '';
}

function choose(item: SkillEntry) {
  if (dirty.value && !window.confirm('当前技能有未保存的修改，切换后放弃这些修改吗？')) return;
  selected.value = item.skill_id;
  conflictRefreshed.value = false;
  revision.value = item.active_revision;
  title.value = item.active.title;
  content.value = item.active.content;
  displayedVersionContent.value = item.active.content;
  baselineTitle.value = item.active.title;
  baselineContent.value = item.active.content;
  baseRevision.value = item.latest_revision;
  savedContent.value = null;
  newSkill.value = false;
  feedback.value = '';
}

async function readVersion(force = false) {
  if (!force && dirty.value && !window.confirm('当前技能有未保存的修改，读取历史版本后放弃这些修改吗？')) {
    revision.value = entry.value?.active_revision ?? 1;
    return;
  }
  await perform(async () => {
    if (!entry.value) return;
    try {
      const version = await skillCatalogApi.read(entry.value.skill_id, Number(revision.value));
      title.value = version.title;
      content.value = version.content;
      displayedVersionContent.value = version.content;
      conflictRefreshed.value = false;
      displayedVersionContent.value = version.content;
      baselineTitle.value = version.title;
      baselineContent.value = version.content;
      baseRevision.value = entry.value.latest_revision;
      readFailure.value = false;
    } catch (failure) {
      readFailure.value = true;
      retryTarget.value = 'version';
      throw new Error(`版本读取失败：${failure instanceof Error ? failure.message : '请求失败'}`);
    }
  });
}

async function retryReadVersion() {
  if (retryTarget.value === 'list') return perform(load);
  await readVersion(true);
}

async function loadRuns() {
  await perform(async () => {
    const result = await skillCatalogApi.listRuns(runSessionId.value.trim());
    runs.value = result.runs;
  });
}

async function save() {
  await perform(async () => {
    const savedTitle = title.value;
    const savedBody = content.value;
    const result = await skillCatalogApi.save(selected.value, savedTitle, savedBody, baseRevision.value);
    selected.value = result.skill_id;
    revision.value = result.latest_revision;
    title.value = savedTitle;
    content.value = savedBody;
    displayedVersionContent.value = savedBody;
    conflictRefreshed.value = false;
    displayedVersionContent.value = savedBody;
    baselineTitle.value = savedTitle;
    baselineContent.value = savedBody;
    baseRevision.value = result.latest_revision;
    savedContent.value = { skill_id: result.skill_id, title: savedTitle, revision: result.latest_revision, content: savedBody };
    newSkill.value = false;
    try { await load();
      const refreshed = entries.value.find(item => item.skill_id === result.skill_id);
      if (refreshed) {
        selected.value = refreshed.skill_id;
        revision.value = refreshed.active_revision;
      }
      feedback.value = '新版本已保存；内容与 SHA256 已从接口确认。选择版本后可设为生效版本。';
    } catch (failure) {
      entries.value = [...entries.value.filter(item => item.skill_id !== result.skill_id), result];
      retryTarget.value = 'list';
      readFailure.value = true;
      error.value = `版本已保存；技能列表刷新失败：${failure instanceof Error ? failure.message : '请求失败'}`;
    }
  });
  if (error.value.includes('版本已更新')) saveConflict.value = true;
}

async function refreshConflict() {
  const skillId = selected.value;
  const draftTitle = title.value;
  const draftContent = content.value;
  const draftVersion = Number(revision.value);
  await perform(async () => {
    const result = await skillCatalogApi.list();
    entries.value = result.skills;
    const refreshed = entries.value.find(item => item.skill_id === skillId);
    if (!refreshed) throw new Error('技能已不存在，请先读取技能列表');
    selected.value = refreshed.skill_id;
    baseRevision.value = refreshed.latest_revision;
    revision.value = refreshed.active_revision;
    const viewed = await skillCatalogApi.read(refreshed.skill_id, draftVersion);
    title.value = draftTitle;
    content.value = draftContent;
    displayedVersionContent.value = viewed.content;
    conflictRefreshed.value = true;
    error.value = '';
    feedback.value = '版本基准已刷新，当前编辑内容已保留，可重新保存。';
  });
}

async function state(patch: { enabled?: boolean; active_revision?: number }) {
  if (dirty.value && !window.confirm('当前技能有未保存的修改，继续状态操作并放弃这些修改吗？')) return;
  await perform(async () => {
    if (!entry.value) return;
    const id = entry.value.skill_id;
    const updated = await skillCatalogApi.state(entry.value, patch);
    try {
      await load();
      const refreshed = entries.value.find(item => item.skill_id === id);
      if (refreshed) {
        selected.value = refreshed.skill_id;
        revision.value = refreshed.active_revision;
        const activated = patch.active_revision === undefined
          ? refreshed.active
          : refreshed.versions.find(version => version.revision === patch.active_revision)
            ? await skillCatalogApi.read(refreshed.skill_id, patch.active_revision)
            : refreshed.active;
        title.value = activated.title;
        content.value = activated.content;
        displayedVersionContent.value = activated.content;
        conflictRefreshed.value = false;
        baselineTitle.value = activated.title;
        baselineContent.value = activated.content;
        baseRevision.value = refreshed.latest_revision;
      }
    }
    catch (failure) {
      entries.value = entries.value.map(item => item.skill_id === id ? updated : item);
      selected.value = id;
      revision.value = updated.active_revision;
      title.value = updated.active.title;
      content.value = updated.active.content;
      displayedVersionContent.value = updated.active.content;
      baselineTitle.value = updated.active.title;
      baselineContent.value = updated.active.content;
      baseRevision.value = updated.latest_revision;
      retryTarget.value = 'list';
      readFailure.value = true;
      error.value = `状态已更新；技能列表刷新失败：${failure instanceof Error ? failure.message : '请求失败'}`;
    }
    feedback.value = '生效状态已更新，后续运行使用新状态；当前运行保留固定版本。';
  });
}

onMounted(() => perform(load));
</script>

<template>
  <section class="skill-panel" data-testid="skill-panel" :aria-busy="busy || loading">
    <header><h3>技能版本</h3><button data-testid="skill-create" :disabled="busy" @click="create">新建文本技能</button></header>
    <p>技能指引帮助 Agent 选择创作步骤，执行权限与费用确认由服务端管理。每轮启动时固定技能版本。</p>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="savedContent && (readFailure || savedEntry?.latest_revision !== savedContent.revision)" class="saved-content" role="status" data-testid="skill-saved-content">
      已保存版本：{{ savedContent.title }} · v{{ savedContent.revision }} · {{ savedContent.content }}
    </p>
    <button v-if="readFailure" :disabled="busy || loading" data-testid="skill-read-retry" @click="retryReadVersion">重试读取技能</button>
    <button v-if="saveConflict && selected" :disabled="busy || loading" data-testid="skill-conflict-refresh" @click="refreshConflict">刷新版本基准并保留编辑</button>
    <p v-if="feedback" role="status">{{ feedback }}</p>
  <div class="skill-layout" v-if="!savedContent || entry?.latest_revision === savedContent.revision">
      <nav aria-label="技能列表">
        <button v-for="item in entries" :key="item.skill_id" :disabled="busy" :aria-pressed="selected === item.skill_id"
          data-testid="skill-entry" @click="choose(item)">
          {{ item.active.title }} · {{ item.kind === 'builtin' ? '内置' : '文本' }} · {{ item.enabled ? '已启用' : '已停用' }}
        </button>
      </nav>
      <div class="skill-editor" v-if="selected || title || content || newSkill">
        <label>名称<input v-model="title" aria-label="技能名称" maxlength="100" :disabled="busy || entry?.kind === 'builtin'"></label>
        <p v-if="dirty" role="status">有未保存修改</p>
        <template v-if="entry">
          <p>生效 v{{ entry.active_revision }} · 最新 v{{ entry.latest_revision }} · {{ entry.enabled ? '已启用' : '已停用' }}</p>
          <label>查看版本<select v-model="revision" aria-label="查看技能版本" :disabled="busy" @change="() => readVersion()">
            <option v-for="version in entry.versions" :key="version.revision" :value="version.revision">v{{ version.revision }} · {{ version.title }}</option>
          </select></label>
          <p class="skill-sha">SHA256 {{ entry.versions.find(item => item.revision === Number(revision))?.content_sha }}</p>
        </template>
        <label>技能指引<textarea :value="entry && Number(revision) !== entry.latest_revision && !conflictRefreshed ? displayedVersionContent : content" @input="content = ($event.target as HTMLTextAreaElement).value; displayedVersionContent = content" aria-label="技能指引" maxlength="12000" rows="12" :disabled="busy || entry?.kind === 'builtin'" /></label>
        <footer>
          <button v-if="entry?.kind !== 'builtin'" :disabled="busy || !title.trim() || !content.trim()" @click="save">保存新版本</button>
          <template v-if="entry">
            <button :disabled="busy || Number(revision) === entry.active_revision" @click="state({ active_revision: Number(revision) })">
              {{ Number(revision) < entry.active_revision ? '回滚到此版本' : '设为生效版本' }}
            </button>
            <button :disabled="busy" @click="state({ enabled: !entry.enabled })">{{ entry.enabled ? '停用技能' : '启用技能' }}</button>
          </template>
        </footer>
  </div>
      <div v-else class="skill-empty" data-testid="skill-empty">选择技能查看固定版本，或新建文本技能。</div>
    </div>
    <section class="skill-runs" aria-label="Agent运行技能版本">
      <h4>运行版本</h4>
      <div class="run-filter">
        <input v-model="runSessionId" aria-label="运行记录会话编号" placeholder="输入会话编号">
        <button :disabled="busy || !runSessionId.trim()" @click="loadRuns">读取运行版本</button>
      </div>
      <p v-for="run in runs" :key="run.run_id" :data-testid="`skill-run-${run.run_id}`">
        {{ run.run_id }} · {{ run.skills.length ? run.skills.map(item => `${item.title} v${item.revision}`).join('、') : '本轮未启用技能' }}
      </p>
    </section>
  </section>
</template>

<style scoped>
.skill-panel { color: var(--text-primary, #182230); background: var(--bg-primary, #fff); padding: 20px; border: 1px solid var(--border-color, #dce2ea); border-radius: 12px; }
header, footer { display: flex; gap: 12px; align-items: center; flex-wrap: wrap; }
header { justify-content: space-between; }
.skill-layout { display: grid; grid-template-columns: minmax(180px, 1fr) minmax(0, 3fr); gap: 20px; }
.skill-editor { display:flex; flex-direction:column; gap:10px; min-width:0; }.skill-empty{padding:24px;color:var(--text-sub);font-size:12px;border:1px dashed var(--border);border-radius:8px}
.run-filter { display: flex; gap: 10px; max-width: 520px; }
.run-filter input { flex: 1; }
nav, .skill-editor, label { min-width: 0; display: flex; flex-direction: column; gap: 10px; }
button, input, select, textarea { min-width: 0; padding: 9px 12px; border: 1px solid var(--border-color, #dce2ea); border-radius: 7px; color: inherit; background: var(--bg-primary, #fff); font: inherit; }
button { cursor: pointer; text-align: left; }
button[aria-pressed="true"] { border-color: #4077d5; background: #edf4ff; }
.saved-content{padding:10px;border:1px solid var(--success-border);border-radius:6px;background:var(--success-light);color:var(--success-text);overflow-wrap:anywhere}
button:disabled { opacity: .6; cursor: default; }
textarea { resize: vertical; }
.skill-sha { overflow-wrap: anywhere; font-size: 12px; }
[role="alert"] { color: #b42318; }
@media (max-width: 920px) { .skill-layout { grid-template-columns:minmax(130px,1fr) minmax(0,2fr);gap:12px } }
@media (max-width: 720px) { .skill-layout { grid-template-columns:1fr } }
</style>
