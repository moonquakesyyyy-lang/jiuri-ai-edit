<script setup lang="ts">
import { computed, onActivated, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { Archive, ArchiveRestore, ArrowLeft, ArrowRight, BriefcaseBusiness, Clock3, Copy, FolderInput, RefreshCw, Search, Trash2 } from 'lucide-vue-next';
import { useAppStore } from '@/stores/app-state';
import { useAgentSessionStore } from '@/stores/agent-session-store';
import { useProjectSpaceStore } from '@/stores/project-space-store';
import { useCreationHandoffStore } from '@/stores/creation-handoff-store';
import { projectSpaceApi } from '@/services/project-space-api';
import { apiClient } from '@/services/api-client';
import type { ProjectLineage, ProjectLineageTask, ProjectSpaceRecord } from '@/services/agent-session-api';
import VideoPreviewModal from '@/components/common/VideoPreviewModal.vue';

const app = useAppStore();
const agent = useAgentSessionStore();
const space = useProjectSpaceStore();
const handoff = useCreationHandoffStore();
const selected = computed(() => space.selected);
const lineage = computed<ProjectLineage>(() => selected.value?.lineage ?? {
  has_data: false, assets: [], plan: null, generations: [], tasks: [], outputs: [] });
function taskPlanLabel(task: ProjectLineageTask) {
  if (task.plan_revision === 0) return '未绑定剪辑方案';
  if (task.plan_revision == null) return '方案版本未记录';
  return `剪辑方案 v${task.plan_revision}${task.plan ? '' : '（历史内容不可读取）'}`;
}
function assetName(assetId: string) {
  return lineage.value.assets.find((asset) => asset.asset_id === assetId)?.name
    || selected.value?.resources?.find((asset) => asset.asset_id === assetId)?.name || assetId;
}
const titleDraft = ref('');
watch(() => selected.value?.session_id, () => { titleDraft.value = selected.value?.custom_title ?? selected.value?.title ?? ''; }, { immediate: true });
const operation = ref('');
const showArchived = ref(false);
const mediaOpen = ref(false);
const mediaUrl = ref('');
const mediaError = ref('');
const mediaLoading = ref(false);
let mediaGeneration = 0;
const stateNames: Record<string, string> = { queued: '排队中', running: '执行中', cancelling: '取消中',
  succeeded: '已完成', failed: '失败', cancelled: '已取消', unknown: '待核查', done: '已完成',
  draft: '参数草稿', interrupted: '已中断', pending: '待确认', submitting: '提交中', rejected: '已取消',
  adopted: '已采纳', error: '失败' };
const workspaceNames: Record<string, string> = { agent: '自由创作', mix: '批量混剪',
  replicate: '参考片复刻', hypit: '外部调研' };
const moveTarget = ref('');
const deleteArmed = ref(false);
function formatTime(value: string) {
  const date = new Date(value); return Number.isNaN(date.getTime()) ? '' : date.toLocaleString('zh-CN', { hour12: false });
}
function load() { return space.load(); }
async function openDetail(item: ProjectSpaceRecord) {
  await space.open(item.session_id);
  if (space.selected?.session_id === item.session_id) titleDraft.value = space.selected.custom_title ?? space.selected.title;
}
async function continueProject(item: ProjectSpaceRecord) {
  if (operation.value) return;
  operation.value = 'open'; space.error = '';
  try {
    if (item.archived) throw new Error('请先恢复已归档作品，再继续创作。');
    await agent.openProject(item.session_id, item.workspace as 'agent' | 'mix' | 'replicate' | 'hypit');
    app.currentView = 'creation-home'; handoff.conversationOpen = true;
  } catch (cause) { space.error = (cause as Error).message; }
  finally { operation.value = ''; }
}
async function toggleArchive(item: ProjectSpaceRecord) {
  if (operation.value) return;
  operation.value = 'archive'; space.error = '';
  try {
    const result = await space.setArchived(item.session_id, !item.archived, item.index_revision);
    if (result.archived && agent.sessionId === item.session_id) await agent.detachArchivedProject(item.session_id);
  } catch (cause) { space.error = (cause as Error).message; }
  finally { operation.value = ''; }
}
async function saveTitle() {
  if (!selected.value || operation.value) return;
  operation.value = 'title'; space.error = '';
  try { await space.rename(selected.value.session_id, titleDraft.value, selected.value.index_revision); }
  catch (cause) { space.error = (cause as Error).message; }
  finally { operation.value = ''; }
}
async function copyProject() {
  if (!selected.value || operation.value || space.copying) return;
  try { await space.copy(selected.value); }
  catch { /* store 保留错误和原详情 */ }
}
async function moveProject() {
  if (!selected.value || operation.value || !moveTarget.value) return;
  if (moveTarget.value === selected.value.workspace) { moveTarget.value = ''; return; }
  const movedId = selected.value.session_id;
  operation.value = 'move'; space.error = '';
  try {
    await space.move(selected.value, moveTarget.value);
    moveTarget.value = '';
    if (agent.sessionId === movedId) await agent.detachArchivedProject(movedId);
  } catch (cause) { space.error = (cause as Error).message; }
  finally { operation.value = ''; }
}
async function deleteProject() {
  if (!selected.value || operation.value) return;
  if (!deleteArmed.value) { deleteArmed.value = true; return; }
  const deletedId = selected.value.session_id;
  operation.value = 'delete'; space.error = '';
  try {
    await space.remove(selected.value);
    deleteArmed.value = false;
    if (agent.sessionId === deletedId) await agent.detachArchivedProject(deletedId);
  } catch (cause) { space.error = (cause as Error).message; deleteArmed.value = false; }
  finally { operation.value = ''; }
}
async function playOutput(taskId: string, index: number) {
  if (!selected.value) return;
  const sid = selected.value.session_id;
  const token = ++mediaGeneration;
  mediaOpen.value = true; mediaUrl.value = ''; mediaError.value = ''; mediaLoading.value = true;
  try {
    const task = await projectSpaceApi.task(sid, taskId);
    const url = task.result?.output_media_urls?.[index];
    if (!url) throw new Error('成片文件已不可读取。');
    if (token !== mediaGeneration) return;
    mediaUrl.value = /^https?:/i.test(url) ? url : apiClient.getBootstrap().apiBaseUrl.replace(/\/+$/, '') + url;
  } catch (cause) { if (token === mediaGeneration) mediaError.value = (cause as Error).message; }
  finally { if (token === mediaGeneration) mediaLoading.value = false; }
}
function closeMedia() { mediaGeneration += 1; mediaOpen.value = false; mediaUrl.value = ''; }
onMounted(() => { void load(); });
onActivated(() => { void load(); });
onBeforeUnmount(closeMedia);
</script>

<template>
  <main class="project-space" data-testid="project-space-view">
    <header class="space-head"><div><h1><BriefcaseBusiness :size="19" />作品空间</h1><p>查看作品内容，从原会话继续创作。</p></div>
      <button class="space-button" data-testid="project-refresh" :disabled="space.listLoading || Boolean(operation)" @click="load"><RefreshCw :size="15" />刷新</button></header>
    <p v-if="space.error" class="space-error" role="alert">{{ space.error }}</p>
    <section v-if="selected" class="project-detail" data-testid="project-detail">
      <button class="space-button" data-testid="project-back" @click="space.resetSelection"><ArrowLeft :size="14" />返回作品列表</button>
      <header class="detail-head"><div><h2>{{ selected.title }}</h2><p>{{ selected.summary.kind }} · {{ formatTime(selected.updated_at) }}</p></div>
        <div class="detail-actions"><button class="space-button" data-testid="project-detail-copy" :disabled="Boolean(operation) || space.copying || Boolean(selected.busy) || Boolean(selected.archived)" @click="copyProject"><Copy :size="14" />{{ space.copying ? '复制中…' : '复制作品' }}</button><button class="space-button primary" data-testid="project-detail-continue" :disabled="Boolean(operation) || Boolean(selected.archived)" @click="continueProject(selected as ProjectSpaceRecord)">继续创作<ArrowRight :size="14" /></button></div></header>
      <p v-if="space.copyNotice" class="space-success" role="status" data-testid="project-copy-notice">{{ space.copyNotice }}</p>
      <div class="detail-transfer">
        <label>移动到<select v-model="moveTarget" data-testid="project-move-target" :disabled="Boolean(operation) || Boolean(selected.busy)">
          <option value="">选择工作区</option>
          <option v-for="(name, key) in workspaceNames" :key="key" :value="key" :disabled="key === selected.workspace">{{ name }}</option>
        </select></label>
        <button class="space-button" data-testid="project-detail-move" :disabled="Boolean(operation) || Boolean(selected.busy) || !moveTarget" @click="moveProject"><FolderInput :size="14" />移动作品</button>
        <button class="space-button danger" data-testid="project-detail-delete" :disabled="Boolean(operation) || Boolean(selected.busy)" @click="deleteProject"><Trash2 :size="14" />{{ deleteArmed ? '确认永久删除' : '永久删除' }}</button>
      </div>
      <p v-if="deleteArmed" class="space-error" data-testid="project-delete-warning">永久删除会移除本作品的会话、草稿、方案与任务记录；素材与成片文件保留。</p>
      <form class="title-form" @submit.prevent="saveTitle"><label>作品标题<input v-model="titleDraft" data-testid="project-title" maxlength="120" placeholder="输入作品标题" /></label><button class="space-button" data-testid="project-title-save" :disabled="Boolean(operation)">保存标题</button></form>
      <p v-if="selected.busy" class="space-note">作品有待确认或正在执行的操作，可继续创作查看进度。</p>
      <section v-if="selected.pending_items?.length" class="detail-section" data-testid="project-pending"><h3>待处理</h3><ul><li v-for="item in selected.pending_items" :key="item.id">{{ item.label }} · {{ stateNames[item.state] || item.state }}</li></ul></section>
      <section class="detail-section" data-testid="project-assets"><h3>素材 · {{ selected.summary.asset_count }}</h3><ul v-if="selected.snapshot?.manifest.assets.length"><li v-for="asset in selected.snapshot.manifest.assets" :key="asset.asset_id">{{ asset.name }}</li></ul><p v-else>尚未添加素材。</p></section>
      <section v-if="selected.snapshot?.story_draft" class="detail-section" data-testid="project-story"><h3>剧本 · {{ selected.snapshot.story_draft.content.title }}</h3><p>{{ selected.snapshot.story_draft.content.synopsis }}</p><pre>{{ selected.snapshot.story_draft.content.script }}</pre><p>{{ selected.snapshot.story_draft.content.shots.length }} 个分镜 · {{ selected.snapshot.story_draft.content.characters.length }} 位角色</p></section>
      <section v-if="selected.snapshot?.speech_draft" class="detail-section" data-testid="project-speech"><h3>口播 · {{ selected.snapshot.speech_draft.title }}</h3><pre>{{ selected.snapshot.speech_draft.script }}</pre><p>{{ selected.snapshot.speech_draft.segments.length }} 个分段</p></section>
      <section v-if="selected.snapshot?.subtitle_draft || selected.snapshot?.precut_draft" class="detail-section" data-testid="project-subtitle"><h3>字幕与精剪</h3><p v-if="selected.snapshot.subtitle_draft">字幕 v{{ selected.snapshot.subtitle_draft.revision }} · {{ selected.snapshot.subtitle_draft.cues.length }} 条</p><p v-if="selected.snapshot.precut_draft">精剪 v{{ selected.snapshot.precut_draft.revision }} · {{ selected.snapshot.precut_draft.candidates.length }} 个候选</p></section>
      <section v-if="selected.snapshot?.plan" class="detail-section" data-testid="project-plan"><h3>剪辑方案 v{{ selected.snapshot.plan.revision }}</h3><p>{{ selected.snapshot.plan.shots.length }} 个镜头 · {{ selected.snapshot.plan.rationale }}</p></section>
      <section v-if="lineage.has_data" class="detail-section lineage" data-testid="project-lineage"><h3>来源摘要</h3>
        <div class="lineage-stage" data-testid="lineage-assets"><span class="lineage-label">素材</span><p v-if="!lineage.assets.length">无素材记录</p><ul v-else><li v-for="item in lineage.assets" :key="item.asset_id">{{ item.name || item.asset_id }}</li></ul></div>
        <div class="lineage-stage" data-testid="lineage-plan"><span class="lineage-label">当前方案</span><p v-if="!lineage.plan">尚无剪辑方案</p><div v-else><p><template v-if="lineage.plan.revision != null">剪辑方案 v{{ lineage.plan.revision }}</template><template v-else>方案版本未记录</template> · {{ lineage.plan.shot_count }} 个镜头<span v-if="lineage.plan.generated_by"> · {{ lineage.plan.generated_by }}</span></p><p v-if="lineage.plan.derivation" data-testid="lineage-derivation">派生自任务 {{ lineage.plan.derivation.parent_task_id }} 第 {{ lineage.plan.derivation.output_index + 1 }} 条成片<span v-if="lineage.plan.derivation.name">（{{ lineage.plan.derivation.name }}）</span></p></div></div>
        <div class="lineage-stage" data-testid="lineage-generations"><span class="lineage-label">生成记录</span><p v-if="!lineage.generations.length">尚无生成记录</p><ul v-else><li v-for="item in lineage.generations" :key="item.generation_id">{{ item.label }} · {{ item.kind }} · {{ item.model || '未记录模型' }} · {{ stateNames[item.status] || item.status }}<span v-if="item.adopted && item.status !== 'adopted'"> · 已采纳</span><span v-if="item.family === 'story' && item.story_revision != null"> · 剧本 v{{ item.story_revision }}</span><span v-if="item.shot_id"> · 镜头 {{ item.shot_id }}</span><span v-if="item.family === 'speech' && item.speech_revision != null"> · 口播文稿 v{{ item.speech_revision }}</span><span v-if="item.segment_count != null"> · {{ item.segment_count }} 个分段</span><span v-if="item.outputs.length"> · {{ item.outputs.length }} 个产物</span></li></ul></div>
        <div class="lineage-stage" data-testid="lineage-tasks">
          <span class="lineage-label">任务来源</span><p v-if="!lineage.tasks.length">尚无任务记录</p>
          <ul v-else><li v-for="item in lineage.tasks" :key="item.task_id" :data-testid="`lineage-task-${item.task_id}`">
            <p>{{ item.kind || item.type || '任务' }} · {{ stateNames[item.state] || item.state || '状态未知' }} · {{ item.task_id }}<span v-if="item.linked === 'derivation_parent'"> · 来源批次</span></p>
            <p>{{ taskPlanLabel(item) }}<span v-if="item.plan?.generated_by"> · {{ item.plan.generated_by }}</span></p>
            <p v-if="item.plan?.asset_ids?.length">素材 {{ item.plan.asset_ids.map(assetName).join('、') }} → 剪辑方案 v{{ item.plan_revision }} → 本任务</p>
            <p v-if="item.plan?.derivation">派生自任务 {{ item.plan.derivation.parent_task_id }} 第 {{ item.plan.derivation.output_index + 1 }} 条成片<span v-if="item.plan.derivation.name">（{{ item.plan.derivation.name }}）</span></p>
          </li></ul>
        </div>
        <div class="lineage-stage" data-testid="lineage-outputs"><span class="lineage-label">成片</span><p v-if="!lineage.outputs.length">尚无可播放成片记录</p><ul v-else><li v-for="item in lineage.outputs" :key="`${item.task_id}-${item.index}`">{{ item.name }} · 任务 {{ item.task_id }}<span v-if="!item.exists"> · 文件已不可读取</span></li></ul></div>
      </section>
      <p v-for="warning in lineage.warnings || []" :key="warning" class="space-note" role="status">{{ warning }}</p>
      <section v-if="selected.resources?.length" class="detail-section" data-testid="project-resources"><h3>已采纳媒体与音轨 · {{ selected.resources.length }}</h3><ul><li v-for="item in selected.resources" :key="item.asset_id">{{ item.label }} · {{ item.name }}<span v-if="item.shot_id"> · 镜头 {{ item.shot_id }}</span><span v-if="item.segment_id"> · 分段 {{ item.segment_id }}</span></li></ul></section>
      <section class="detail-section" data-testid="project-tasks"><h3>任务与产物 · {{ selected.summary.task_count }}</h3><p v-if="!selected.tasks?.length">尚无执行任务。</p><article v-for="task in selected.tasks" :key="task.task_id" class="detail-task"><p>{{ task.kind }} · {{ stateNames[task.state] || task.state }}<small>{{ task.task_id }}</small></p><button v-for="file in task.files" :key="file.index" class="space-button" :disabled="!file.exists || task.state !== 'succeeded' || task.system !== 'v2' || file.name.toLowerCase().endsWith('.srt')" :data-testid="`project-output-${task.task_id}-${file.index}`" @click="playOutput(task.task_id, file.index)">播放 {{ file.name }}</button></article></section>
      <button class="space-button" data-testid="project-detail-archive" :disabled="Boolean(operation) || (!selected.archived && selected.busy)" @click="toggleArchive(selected)">{{ selected.archived ? '恢复作品' : '归档作品' }}</button>
    </section>
    <template v-else>
      <div class="space-search"><Search :size="16" /><input v-model="space.query" data-testid="project-search" type="search" placeholder="搜索标题、素材、剧本、任务类型" @input="load" /></div>
      <p v-if="space.listLoading || space.loading" class="space-note" role="status">正在读取作品…</p>
      <p v-if="!space.listLoading && !space.projects.length" class="space-empty">{{ space.query ? '没有匹配的作品。' : '创作后，作品会在这里汇集。' }}</p>
      <section v-if="space.projects.length" class="project-list" data-testid="project-list" aria-label="最近作品"><article v-for="item in space.projects" :key="item.session_id" class="project-row" :data-testid="`project-${item.session_id}`"><div class="project-main"><button class="project-title-button" :data-testid="`project-detail-${item.session_id}`" @click="openDetail(item)">{{ item.title }}</button><p class="project-excerpt">{{ item.summary.excerpt || '尚无创作描述' }}</p><div class="project-meta"><span>{{ item.summary.kind }}</span><span>{{ item.summary.asset_count }} 项素材</span><span>{{ item.summary.task_count }} 项任务</span><span><Clock3 :size="12" />{{ formatTime(item.updated_at) }}</span></div><ul v-if="item.summary.asset_names.length" class="asset-tags"><li v-for="(name, index) in item.summary.asset_names.slice(0,4)" :key="index">{{ name }}</li></ul></div><div class="project-actions"><button class="space-button primary" :disabled="Boolean(operation)" :data-testid="`project-continue-${item.session_id}`" @click="continueProject(item)">继续创作<ArrowRight :size="14" /></button><button class="icon-button" :disabled="Boolean(operation) || item.busy" :data-testid="`project-archive-${item.session_id}`" aria-label="归档作品" title="归档作品" @click="toggleArchive(item)"><Archive :size="15" /></button></div></article></section>
      <button v-if="space.archived.length" class="space-button archived-toggle" data-testid="project-show-archived" @click="showArchived = !showArchived"><ArchiveRestore :size="15" />已归档 · {{ space.archived.length }}</button>
      <section v-if="showArchived" class="archived-section"><article v-for="item in space.archived" :key="item.session_id" class="project-row" :data-testid="`archived-project-${item.session_id}`"><div class="project-main"><button class="project-title-button" @click="openDetail(item)">{{ item.title }}</button><p>{{ item.summary.kind }}</p></div><button class="space-button" :disabled="Boolean(operation)" :data-testid="`project-restore-${item.session_id}`" @click="toggleArchive(item)">恢复</button></article></section>
    </template>
    <VideoPreviewModal :is-open="mediaOpen" :asset="null" :video-url="mediaUrl" :loading="mediaLoading" :error="mediaError" @close="closeMedia" />
  </main>
</template>

<style scoped>
.project-space{height:100%;min-height:0;overflow:auto;padding:28px 32px;color:var(--text-body);background:var(--bg-app)}.space-head{display:flex;align-items:center;justify-content:space-between;gap:16px;max-width:1180px;margin:0 auto 22px}.space-head h1{display:flex;align-items:center;gap:9px;font-size:20px;color:var(--text-title)}.space-head p{margin-top:5px;font-size:12px;color:var(--text-sub)}.space-search{display:flex;align-items:center;gap:9px;max-width:1180px;margin:0 auto 18px;padding:0 12px;border:1px solid var(--border);border-radius:6px;background:var(--surface);color:var(--text-muted)}.space-search input{width:100%;min-width:0;padding:10px 0;border:0;outline:0;background:transparent;color:var(--text-body);font:inherit}.project-list,.archived-section,.space-empty,.space-error,.space-note{max-width:1180px;margin-left:auto;margin-right:auto}.project-list{border-top:1px solid var(--border)}.project-row{display:flex;align-items:center;justify-content:space-between;gap:18px;padding:16px 4px;border-bottom:1px solid var(--border)}.project-main{min-width:0}.project-main h2{font-size:14px;color:var(--text-title)}.project-excerpt{overflow:hidden;margin-top:5px;color:var(--text-sub);font-size:12px;text-overflow:ellipsis;white-space:nowrap}.project-meta{display:flex;flex-wrap:wrap;gap:10px;margin-top:8px;color:var(--text-muted);font-size:11px}.project-meta span{display:inline-flex;align-items:center;gap:4px}.asset-tags{display:flex;flex-wrap:wrap;gap:6px;margin-top:7px;list-style:none}.asset-tags li{max-width:220px;overflow:hidden;padding:3px 7px;border:1px solid var(--border);border-radius:4px;color:var(--text-sub);font-size:10px;text-overflow:ellipsis;white-space:nowrap}.project-actions{display:flex;flex-shrink:0;align-items:center;gap:7px}.space-button,.icon-button{display:inline-flex;align-items:center;justify-content:center;gap:6px;padding:7px 10px;border:1px solid var(--border);border-radius:5px;background:var(--surface);color:var(--text-body);font:inherit;font-size:12px;cursor:pointer}.space-button:disabled{opacity:.5}.space-button.primary{border-color:var(--brand);color:var(--text-title)}.icon-button{width:34px;height:34px;padding:0}.space-empty,.space-note{padding:28px 0;color:var(--text-sub);font-size:13px}.space-error{padding:10px;color:var(--danger-text);font-size:12px}.archived-section{margin-top:25px;border-top:1px solid var(--border)}.archived-section summary{display:flex;align-items:center;gap:7px;padding:12px 3px;color:var(--text-sub);font-size:12px;cursor:pointer}.archived-row{padding-left:14px}.archived-row h2{font-weight:500}@media(max-width:700px){.project-space{padding:20px 14px}.project-row{align-items:flex-start;flex-direction:column;gap:10px}.project-actions{align-self:flex-end}.space-meta{gap:7px}}
.project-detail{max-width:1180px;margin:auto}.detail-head{display:flex;align-items:center;justify-content:space-between;gap:12px;margin:20px 0}.detail-head h2{font-size:18px;color:var(--text-title)}.detail-head p,.detail-section p{color:var(--text-sub);font-size:12px;line-height:1.7}.detail-actions{display:flex;align-items:center;gap:8px}.space-success{max-width:1180px;margin:0 auto;color:var(--success-text,var(--text-sub));font-size:12px}.title-form{display:flex;align-items:end;gap:10px;margin:18px 0}.title-form label{display:flex;flex:1;flex-direction:column;gap:6px;font-size:12px}.title-form input{padding:9px;border:1px solid var(--border);border-radius:5px;background:var(--surface);color:var(--text-body);font:inherit;min-width:0}.detail-section{padding:17px 0;border-top:1px solid var(--border)}.detail-section h3{font-size:14px;margin-bottom:9px}.detail-section ul{padding-left:18px;font-size:12px;line-height:1.9;overflow-wrap:anywhere}.detail-section pre{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit;font-size:12px;line-height:1.8;margin:8px 0;color:var(--text-body)}.detail-task{padding:9px 0}.detail-task small{display:block;color:var(--text-muted);font-size:10px}.project-title-button{background:transparent;border:0;padding:0;font:inherit;font-size:14px;font-weight:600;color:var(--text-title);cursor:pointer;text-align:left;overflow-wrap:anywhere}.archived-toggle{margin:20px 0}.project-main{flex:1}.project-row{min-width:0}.project-excerpt{max-width:750px}.space-search:focus-within{outline:1px solid var(--brand)}@media(max-width:700px){.detail-head{align-items:flex-start;flex-direction:column}.detail-actions{align-self:stretch;flex-wrap:wrap}.title-form{align-items:stretch;flex-direction:column}.project-space{box-sizing:border-box}}
.detail-transfer{display:flex;flex-wrap:wrap;align-items:end;gap:9px;padding:14px 0;border-top:1px solid var(--border);font-size:12px}
.detail-transfer label{display:flex;align-items:center;gap:7px;color:var(--text-sub)}
.detail-transfer select{padding:7px 9px;border:1px solid var(--border);border-radius:5px;background:var(--surface);color:var(--text-body);font:inherit;font-size:12px}
.space-button.danger{border-color:var(--danger-text,var(--border));color:var(--danger-text,var(--text-body))}
.lineage-stage{display:grid;grid-template-columns:88px minmax(0,1fr);gap:10px;padding:5px 0;font-size:12px}
.lineage-label{color:var(--text-muted)}
.lineage-stage p,.lineage-stage ul{margin:0}
</style>
