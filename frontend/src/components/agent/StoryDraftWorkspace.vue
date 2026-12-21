<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { useAgentSessionStore } from '@/stores/agent-session-store';
import StoryShotGenerationPanel from './StoryShotGenerationPanel.vue';
import WorkspaceDraftRecovery from './WorkspaceDraftRecovery.vue';
import type { StoryDraftContent, StoryDraftDocument, StoryShotGeneration } from '@/types/story-draft';
import { clearWorkspaceDraft, readWorkspaceDraft, writeWorkspaceDraft } from '@/utils/workspace-drafts';

const emit = defineEmits<{ close: []; 'plan-prepared': []; 'confirmation-created': [generationId: string] }>();
const store = useAgentSessionStore();
function emptyContent(): StoryDraftContent {
  return { schema_version: 1, title: '', synopsis: '', audience: '', purpose: '', style: '', script: '',
    episodes: [], characters: [], scenes: [], shots: [] };
}
const clone = <T,>(value: T): T => JSON.parse(JSON.stringify(value));
const content = ref<StoryDraftContent>(emptyContent());
const baseStoryId = ref('');
const baseRevision = ref(0);
const baseline = ref(JSON.stringify(content.value));
const advanced = ref(JSON.stringify(content.value, null, 2));
const advancedBaseline = ref(advanced.value);
const error = ref('');
const status = ref('');
const validation = ref<string[]>([]);
const busy = ref(false);
const selectedTab = ref<'episodes' | 'characters' | 'scenes' | 'shots'>('episodes');
const tabs = [{ id: 'episodes', label: '章节' }, { id: 'characters', label: '角色' }, { id: 'scenes', label: '场景' }, { id: 'shots', label: '分镜' }] as const;
const dirty = computed(() => JSON.stringify(content.value) !== baseline.value || advanced.value !== advancedBaseline.value);
const snapshotDocument = computed(() => {
  if (store.snapshot?.session.session_id !== store.sessionId) return null;
  const document = store.snapshot?.story_draft;
  return document?.session_id === store.sessionId ? document : null;
});
const newerRevision = computed(() => snapshotDocument.value && snapshotDocument.value.revision > baseRevision.value
  ? snapshotDocument.value.revision : null);
const assets = computed(() => store.snapshot?.session.session_id === store.sessionId ? store.snapshot?.manifest?.assets ?? [] : []);
const currentPlan = computed(() => store.snapshot?.session.session_id === store.sessionId
  && store.snapshot?.plan?.session_id === store.sessionId ? store.snapshot.plan : null);
const savedContent = computed(() => JSON.parse(baseline.value) as StoryDraftContent);
const savedShots = computed(() => savedContent.value.shots);
const currentBindings = computed(() => Object.fromEntries(Object.entries(bindings.value).map(([shotId, value]) => [shotId, {
  assetId: value.assetId, start: value.start, end: value.end,
}])));
const storyGenerations = computed<StoryShotGeneration[]>(() => {
  if (store.snapshot?.session.session_id !== store.sessionId) return [];
  return store.snapshot.story_generations ?? [];
});
type EditBinding = { assetId: string; start: string | number; end: string | number };
const bindings = ref<Record<string, EditBinding>>({});
const editedBindings = new Set<string>();
const replaceExistingPlan = ref(false);
const preparationIssues = ref<{ shot_id: string; code: string; message: string }[]>([]);
function clearBindings() { bindings.value = {}; editedBindings.clear(); preparationIssues.value = []; replaceExistingPlan.value = false; }
function hydrateBindings() {
  const document = snapshotDocument.value;
  const source = currentPlan.value?.source?.story_binding;
  if (!document || !source || document.revision !== baseRevision.value || source.story_id !== document.story_id
    || source.story_revision !== document.revision || !Array.isArray(source.bindings)) return;
  const counts = new Map<unknown, number>();
  for (const saved of source.bindings) counts.set(saved.story_shot_id, (counts.get(saved.story_shot_id) ?? 0) + 1);
  for (const saved of source.bindings) {
    const shotId = saved.story_shot_id;
    const assetId = saved.asset_id;
    const start = saved.start;
    const end = saved.end;
    const shot = document.content.shots.find(item => item.shot_id === shotId);
    const asset = assets.value.find(item => item.asset_id === assetId);
    const duration = asset?.duration;
    const planIndex = saved.plan_shot_index;
    const planShot = typeof planIndex === 'number' && Number.isSafeInteger(planIndex) && planIndex >= 0
      ? currentPlan.value?.shots?.[planIndex] : null;
    const local = bindings.value[String(shotId)];
    if (local && (local.assetId || String(local.start).trim() || String(local.end).trim())) continue;
    if (typeof shotId !== 'string' || editedBindings.has(shotId)
      || !shot || counts.get(shotId) !== 1 || !planShot
      || planShot.asset_id !== assetId || planShot.source_start_seconds !== start || planShot.source_end_seconds !== end
      || typeof assetId !== 'string' || !shotAssets(shotId).some(asset => asset.asset_id === assetId)
      || typeof start !== 'number' || !Number.isFinite(start) || start < 0
      || typeof end !== 'number' || !Number.isFinite(end) || end - start <= 0.05
      || typeof duration !== 'number' || !Number.isFinite(duration) || end > duration
      || Math.abs(end - start - shot.duration_seconds) > 0.05) {
      if (typeof shotId === 'string' && shot && !editedBindings.has(shotId)) {
        const message = '已保存的素材区间需重新核对，请选择素材并填写起止时间。';
        if (!preparationIssues.value.some(issue => issue.shot_id === shotId && issue.code === 'RESTORE_BINDING')) {
          preparationIssues.value.push({ shot_id: shotId, code: 'RESTORE_BINDING', message });
        }
      }
      continue;
    }
    bindings.value[shotId] = { assetId, start, end };
  }
}
function binding(shotId: string): EditBinding {
  return bindings.value[shotId] ?? (bindings.value[shotId] = { assetId: '', start: '', end: '' });
}
function shotAssets(shotId: string) {
  if (!baseRevision.value) return [];
  const saved = JSON.parse(baseline.value) as StoryDraftContent;
  const references = saved.shots.find(shot => shot.shot_id === shotId)?.source_asset_ids ?? [];
  return assets.value.filter(asset => references.includes(asset.asset_id));
}
function assetDuration(assetId: string) {
  const duration = assets.value.find(asset => asset.asset_id === assetId)?.duration;
  return typeof duration === 'number' && Number.isFinite(duration) ? `${duration} 秒` : '待核对';
}
const nextOrder = (items: { order: number }[]) => Math.max(0, ...items.map(item => Number.isFinite(item.order) ? item.order : 0)) + 1;
function toggleCharacter(ids: string[], characterId: string, checked: boolean) {
  const index = ids.indexOf(characterId);
  if (checked && index < 0) ids.push(characterId);
  else if (!checked && index >= 0) ids.splice(index, 1);
  edit();
}
type PendingStoryRequest = { id: string; payload: Record<string, unknown> } | null;
type Buffer = { content: StoryDraftContent; storyId: string; baseRevision: number; baseline: string; advanced: string; advancedBaseline: string;
  pendingRequest: PendingStoryRequest };
const buffers = new Map<string, Buffer>();
const pendingRequest = ref<PendingStoryRequest>(null);
const storageNotice = ref('');
let activeSession = '';
let generation = 0;
let restoringSnapshot = false;
function setAdvanced() {
  advanced.value = JSON.stringify(content.value, null, 2);
  advancedBaseline.value = advanced.value;
}
function loadDocument(document: StoryDraftDocument | null) {
  const previous = restoringSnapshot;
  restoringSnapshot = true;
  try {
    if (baseRevision.value !== (document?.revision ?? 0)) clearBindings();
    content.value = clone(document?.content ?? emptyContent());
    baseStoryId.value = document?.story_id ?? '';
    baseRevision.value = document?.revision ?? 0;
    baseline.value = JSON.stringify(content.value);
    setAdvanced();
    validation.value = [];
    hydrateBindings();
  } finally { restoringSnapshot = previous; }
}
function persistDraft() {
  if (restoringSnapshot || !activeSession || !dirty.value) return;
  storageNotice.value = writeWorkspaceDraft({ scope: activeSession, document: 'story', documentId: baseStoryId.value,
    baseRevision: baseRevision.value, baseline: baseline.value,
    content: { ...clone(content.value), advanced: advanced.value, advancedBaseline: advancedBaseline.value }, pendingRequest: pendingRequest.value });
}
watch(() => store.sessionId, sid => {
  persistDraft();
  if (activeSession && dirty.value) buffers.set(activeSession, { content: clone(content.value), storyId: baseStoryId.value, baseRevision: baseRevision.value,
    baseline: baseline.value, advanced: advanced.value, advancedBaseline: advancedBaseline.value, pendingRequest: clone(pendingRequest.value) });
  else if (activeSession) buffers.delete(activeSession);
  restoringSnapshot = true;
  activeSession = sid;
  clearBindings();
  generation += 1;
  busy.value = false;
  error.value = '';
  status.value = '';
  validation.value = [];
  pendingRequest.value = null;
  storageNotice.value = '';
  try {
    const saved = buffers.get(sid);
    if (saved) {
      content.value = clone(saved.content); baseStoryId.value = saved.storyId; baseRevision.value = saved.baseRevision; baseline.value = saved.baseline;
      advanced.value = saved.advanced; advancedBaseline.value = saved.advancedBaseline;
      pendingRequest.value = clone(saved.pendingRequest);
    } else {
      const restored = readWorkspaceDraft<StoryDraftContent & { advanced?: string; advancedBaseline?: string }>(sid, 'story');
      storageNotice.value = restored.notice;
      const server = snapshotDocument.value;
      loadDocument(server);
      if (restored.draft) {
        const { advanced: storedAdvanced, advancedBaseline: storedAdvancedBaseline, ...storedContent } = restored.draft.content;
        const restoredContent = ensureContent(storedContent);
        const restoredBaseline = ensureContent(JSON.parse(restored.draft.baseline));
        content.value = restoredContent;
        baseStoryId.value = restored.draft.documentId || '';
        baseRevision.value = restored.draft.baseRevision;
        baseline.value = JSON.stringify(restoredBaseline);
        advanced.value = typeof storedAdvanced === 'string' ? storedAdvanced : JSON.stringify(content.value, null, 2);
        advancedBaseline.value = typeof storedAdvancedBaseline === 'string' ? storedAdvancedBaseline : JSON.stringify(restoredBaseline, null, 2);
        pendingRequest.value = clone(restored.draft.pendingRequest as PendingStoryRequest ?? null);
        status.value = !server || server.revision === restored.draft.baseRevision ? '已恢复本地故事草稿'
          : `本地草稿基于 v${restored.draft.baseRevision}；服务端当前 v${server.revision}，重载或合并前保存会按旧版本校验。`;
      }
    }
  } catch {
    loadDocument(snapshotDocument.value);
    storageNotice.value = '本地故事草稿格式无法读取，原记录已保留，请核对或导出后恢复。';
  } finally { restoringSnapshot = false; }
}, { immediate: true, flush: 'sync' });
watch([() => JSON.stringify(content.value), advanced, dirty, pendingRequest], persistDraft, { flush: 'sync' });
watch(snapshotDocument, document => {
  if (!document || document.session_id !== activeSession || busy.value) return;
  if (!dirty.value) { loadDocument(document); return; }
  if (document.revision === baseRevision.value && JSON.stringify(document.content) === baseline.value) return;
  if (document.revision > baseRevision.value) {
    persistDraft();
    status.value = `服务端已更新到 v${document.revision}，本地草稿仍基于 v${baseRevision.value}；保存会触发版本冲突，重载或合并后再继续。`;
  }
}, { deep: true });
watch(() => `${store.sessionId}:${snapshotDocument.value?.revision ?? 0}`, () => { clearBindings(); hydrateBindings(); }, { flush: 'sync' });
watch(() => currentPlan.value?.revision, () => { replaceExistingPlan.value = false; });
watch([currentPlan, snapshotDocument, assets], hydrateBindings, { deep: true });

function ensureContent(value: unknown): StoryDraftContent {
  const candidate = value as StoryDraftContent;
  if (!candidate || candidate.schema_version !== 1 || !['title', 'synopsis', 'audience', 'purpose', 'style', 'script']
    .every(key => typeof (candidate as unknown as Record<string, unknown>)[key] === 'string')
    || !['episodes', 'characters', 'scenes', 'shots'].every(key => Array.isArray((candidate as unknown as Record<string, unknown>)[key]))) {
    throw new Error('草稿格式不完整，请保留基本信息、章节、角色、场景和分镜列表。');
  }
  for (const key of ['episodes', 'characters', 'scenes', 'shots'] as const) {
    if (candidate[key].some(item => !item || typeof item !== 'object' || Array.isArray(item))) throw new Error('列表中的每项须为完整内容。');
  }
  const schemas = {
    episodes: { text: ['episode_id', 'title', 'content', 'synopsis'], arrays: [], numbers: ['order'] },
    characters: { text: ['character_id', 'name', 'appearance', 'role'], arrays: ['reference_asset_ids'], numbers: [] },
    scenes: { text: ['scene_id', 'name', 'description', 'lighting'], arrays: ['reference_asset_ids'], numbers: [] },
    shots: { text: ['shot_id', 'episode_id', 'scene_id', 'visual_prompt', 'video_prompt', 'dialogue', 'voiceover', 'continuity'], arrays: ['character_ids', 'source_asset_ids'], numbers: ['order', 'duration_seconds'] },
  };
  for (const key of ['episodes', 'characters', 'scenes', 'shots'] as const) {
    const schema = schemas[key];
    for (const [index, item] of candidate[key].entries()) {
      const record = item as unknown as Record<string, unknown>;
      if (schema.text.some(field => typeof record[field] !== 'string')
        || schema.arrays.some(field => !Array.isArray(record[field]) || !(record[field] as unknown[]).every(value => typeof value === 'string'))
        || schema.numbers.some(field => typeof record[field] !== 'number' || !Number.isFinite(record[field]))) {
        throw new Error(`${tabs.find(tab => tab.id === key)?.label}第 ${index + 1} 项字段不完整，请核对文本、编号、时长和引用列表。`);
      }
    }
  }
  return clone(candidate);
}
function applyAdvanced() {
  try {
    content.value = ensureContent(JSON.parse(advanced.value));
    setAdvanced();
    error.value = '';
  } catch (cause) { error.value = cause instanceof SyntaxError ? `内容格式无法读取：${cause.message}` : (cause as Error).message; }
}
function edit() { if (advanced.value === advancedBaseline.value) setAdvanced(); status.value = ''; }
const id = (prefix: string) => `${prefix}_${globalThis.crypto?.randomUUID?.() ?? `${Date.now()}_${Math.random().toString(36).slice(2)}`}`;
function addItem() {
  if (selectedTab.value === 'episodes') content.value.episodes.push({ episode_id: id('episode'), order: nextOrder(content.value.episodes), title: '', content: '', synopsis: '' });
  if (selectedTab.value === 'characters') content.value.characters.push({ character_id: id('character'), name: '', appearance: '', role: '', reference_asset_ids: [] });
  if (selectedTab.value === 'scenes') content.value.scenes.push({ scene_id: id('scene'), name: '', description: '', lighting: '', reference_asset_ids: [] });
  if (selectedTab.value === 'shots') content.value.shots.push({ shot_id: id('shot'), episode_id: content.value.episodes[0]?.episode_id ?? '',
    order: nextOrder(content.value.shots), character_ids: [], scene_id: content.value.scenes[0]?.scene_id ?? '', duration_seconds: 5,
    visual_prompt: '', video_prompt: '', dialogue: '', voiceover: '', continuity: '', source_asset_ids: [] });
  edit();
}
const readiness = computed(() => {
  const missing = [];
  if (!content.value.script.trim()) missing.push('剧本文本');
  if (!content.value.characters.length) missing.push('角色资料');
  if (!content.value.scenes.length) missing.push('场景资料');
  if (!content.value.shots.length) missing.push('分镜内容');
  if (content.value.shots.some(shot => !shot.source_asset_ids?.length)) missing.push('分镜素材引用');
  return missing;
});
function resultDocument(response: any, sid: string): StoryDraftDocument | null {
  const result = response?.result;
  const document = result?.story_draft ?? result?.document ?? (result?.story_id ? result : null);
  if (document && document.session_id !== sid) throw new Error('返回草稿属于其他会话，当前输入已保留，请重载核对。');
  return document?.session_id === sid ? document : null;
}
function assertResponse(response: any) {
  if (response?.ok === false) throw new Error(response?.error?.message || response?.result?.message || response?.result?.error?.message || '草稿操作未完成，请重试。');
}
async function save() {
  if (busy.value || !store.sessionId) return;
  error.value = ''; status.value = '';
  if (advanced.value !== advancedBaseline.value) { applyAdvanced(); if (error.value) return; }
  const sid = store.sessionId;
  const token = generation;
  const submitted = clone(content.value);
  const submittedJSON = JSON.stringify(submitted);
  if (!pendingRequest.value || JSON.stringify(pendingRequest.value.payload.content) !== submittedJSON
    || pendingRequest.value.payload.base_revision !== baseRevision.value) {
    pendingRequest.value = { id: id('story'), payload: { content: submitted, base_revision: baseRevision.value, source_text: submitted.script } };
  }
  const request = pendingRequest.value;
  persistDraft();
  busy.value = true;
  try {
    const response = await store.callTool(baseRevision.value ? 'update_story_draft' : 'prepare_story_draft',
      { ...request.payload, client_request_id: request.id });
    if (token !== generation || sid !== store.sessionId) return;
    assertResponse(response);
    const document = resultDocument(response, sid) ?? snapshotDocument.value;
    if (!document || document.revision <= baseRevision.value) throw new Error('保存结果尚未恢复，请重载草稿核对版本。');
    if (JSON.stringify(content.value) === submittedJSON && advanced.value === advancedBaseline.value) loadDocument(document);
    else { baseStoryId.value = document.story_id; baseRevision.value = document.revision; baseline.value = JSON.stringify(document.content); }
    buffers.delete(sid);
    pendingRequest.value = null;
    if (dirty.value) persistDraft();
    else storageNotice.value = clearWorkspaceDraft(sid, 'story');
    status.value = `已保存 v${document.revision}`;
  } catch (cause) { if (token === generation) error.value = (cause as Error).message; }
  finally { if (token === generation) busy.value = false; }
}
async function reload() {
  if (busy.value || !store.sessionId) return;
  const sid = store.sessionId; const token = generation;
  busy.value = true; error.value = ''; status.value = '';
  try {
    const response = await store.callTool('get_story_draft', {});
    if (token !== generation || sid !== store.sessionId) return;
    assertResponse(response);
    const document = resultDocument(response, sid) ?? snapshotDocument.value;
    if (!document) throw new Error('当前会话还没有已保存草稿。');
    loadDocument(document); buffers.delete(sid); pendingRequest.value = null;
    storageNotice.value = clearWorkspaceDraft(sid, 'story'); status.value = `已重载 v${document.revision}`;
  } catch (cause) { if (token === generation) error.value = (cause as Error).message; }
  finally { if (token === generation) busy.value = false; }
}
async function validate() {
  if (busy.value || !store.sessionId || !baseRevision.value || dirty.value) return;
  const sid = store.sessionId; const token = generation;
  busy.value = true; error.value = ''; validation.value = [];
  try {
    const response = await store.callTool('validate_story_draft', { revision: baseRevision.value });
    if (token !== generation || sid !== store.sessionId) return;
    assertResponse(response);
    const result = response?.result ?? {};
    const issues = result.issues ?? result.errors ?? result.missing ?? [];
    validation.value = Array.isArray(issues) ? issues.map((issue: unknown) => typeof issue === 'string' ? issue
      : String((issue as { message?: string })?.message || JSON.stringify(issue))) : [String(issues)];
    status.value = validation.value.length || result.valid === false ? '草稿检查已完成，请查看待补充内容。' : '草稿检查通过';
  } catch (cause) { if (token === generation) error.value = (cause as Error).message; }
  finally { if (token === generation) busy.value = false; }
}
async function preparePlan() {
  if (busy.value || !store.sessionId || !baseRevision.value || dirty.value) return;
  error.value = ''; status.value = ''; preparationIssues.value = [];
  if (newerRevision.value) { error.value = '草稿已有新版本，请重载后重新填写剪辑素材与区间。'; return; }
  if (currentPlan.value && !replaceExistingPlan.value) { error.value = `请先勾选替换当前剪辑方案 v${currentPlan.value.revision}。`; return; }
  const saved = JSON.parse(baseline.value) as StoryDraftContent;
  if (!saved.shots.length) { error.value = '请先添加分镜并保存草稿。'; return; }
  const requestedBindings: { shot_id: string; asset_id: string; source_start_seconds: number; source_end_seconds: number }[] = [];
  for (const shot of saved.shots) {
    const value = binding(shot.shot_id);
    if (!value.assetId || !shotAssets(shot.shot_id).some(asset => asset.asset_id === value.assetId)) {
      preparationIssues.value.push({ shot_id: shot.shot_id, code: 'MISSING_ASSET', message: '请选择已保存引用中的剪辑素材。' });
      continue;
    }
    const start = Number(value.start); const end = Number(value.end);
    if (!String(value.start).trim() || !String(value.end).trim() || !Number.isFinite(start) || !Number.isFinite(end) || start < 0 || end <= start) {
      preparationIssues.value.push({ shot_id: shot.shot_id, code: 'MISSING_RANGE', message: '请填写有效的素材起点与终点，终点须大于起点。' });
      continue;
    }
    requestedBindings.push({ shot_id: shot.shot_id, asset_id: value.assetId, source_start_seconds: start, source_end_seconds: end });
  }
  if (preparationIssues.value.length) return;
  const sid = store.sessionId; const token = generation; const storyRevision = baseRevision.value;
  busy.value = true;
  try {
    const response = await store.callTool('prepare_story_edit_plan', { base_story_revision: storyRevision,
      base_plan_revision: currentPlan.value?.revision ?? 0, client_request_id: id('story-plan'),
      bindings: requestedBindings, replace_existing_plan: replaceExistingPlan.value });
    if (token !== generation || sid !== store.sessionId) return;
    assertResponse(response);
    if (baseRevision.value !== storyRevision || (snapshotDocument.value && snapshotDocument.value.revision !== storyRevision)) {
      error.value = '草稿版本已变化，请重载后核对当前剪辑方案。'; return;
    }
    if (!response?.result?.ready) {
      preparationIssues.value = response?.result?.requirements ?? [];
      status.value = '请补齐逐镜准备条件后再生成剪辑方案。'; return;
    }
    if (response.result.plan?.session_id !== sid) throw new Error('返回剪辑方案属于其他会话，请重新核对。');
    status.value = `已生成剪辑方案 v${response.result.plan.revision}`;
    emit('plan-prepared');
  } catch (cause) { if (token === generation) error.value = (cause as Error).message; }
  finally { if (token === generation) busy.value = false; }
}
</script>

<template>
  <section class="story-workspace" data-testid="story-draft-workspace">
    <header class="story-header"><div><h2>剧本与分镜草稿</h2><p>整理剧本、角色、场景与分镜，保存文本和素材引用。</p></div><button type="button" class="story-button" @click="emit('close')">返回方案</button></header>
    <div class="story-meta"><span>{{ baseRevision ? `草稿 v${baseRevision}` : '新草稿' }}</span><span v-if="dirty" data-testid="story-unsaved">有未保存修改</span></div>
    <p v-if="!store.sessionId" class="story-notice">进入具体会话后可保存草稿。</p>
    <p v-if="newerRevision && dirty" class="story-notice" data-testid="story-new-version">已收到 v{{ newerRevision }}，当前修改仍保留。重载将替换当前输入。</p>
    <p v-if="error" class="story-error" role="alert" data-testid="story-error">{{ error }}</p>
    <p v-if="status" role="status" data-testid="story-status">{{ status }}</p>
    <p v-if="storageNotice" class="story-notice" role="status" data-testid="story-storage-notice">{{ storageNotice }}</p>
    <WorkspaceDraftRecovery v-if="storageNotice" :scope="store.sessionId" document="story" :notice="storageNotice" @retry="persistDraft" />
    <fieldset :disabled="busy || !store.sessionId" class="story-fields" @input="edit" @change="edit">
      <div class="story-grid"><label>标题<input v-model="content.title" data-testid="story-title" /></label><label>受众<input v-model="content.audience" data-testid="story-audience" /></label><label>用途<input v-model="content.purpose" /></label><label>风格<input v-model="content.style" /></label></div>
      <label>故事梗概<textarea v-model="content.synopsis" rows="3" data-testid="story-synopsis" /></label>
      <label>剧本文本<textarea v-model="content.script" rows="7" data-testid="story-script" placeholder="写入故事内容，再整理章节、角色和分镜。" /></label>
      <div class="story-tabs" role="tablist" aria-label="草稿内容"><button v-for="tab in tabs" :key="tab.id" type="button" role="tab" :aria-selected="selectedTab === tab.id" :data-testid="`story-tab-${tab.id}`" @click="selectedTab = tab.id">{{ tab.label }} {{ content[tab.id].length }}</button></div>
      <div class="story-list">
        <template v-if="selectedTab === 'episodes'"><article v-for="(episode, index) in content.episodes" :key="episode.episode_id" class="story-card" data-testid="story-episode"><div class="card-head"><strong>第 {{ index + 1 }} 章</strong><button type="button" @click="content.episodes.splice(index, 1); edit()">移除章节</button></div><label>章节标题<input v-model="episode.title" /></label><label>章节梗概<textarea v-model="episode.synopsis" rows="2" /></label><label>章节内容<textarea v-model="episode.content" rows="4" /></label></article></template>
        <template v-if="selectedTab === 'characters'"><article v-for="(character, index) in content.characters" :key="character.character_id" class="story-card" data-testid="story-character"><div class="card-head"><strong>角色 {{ index + 1 }}</strong><button type="button" @click="content.characters.splice(index, 1); edit()">移除角色</button></div><label>姓名<input v-model="character.name" /></label><label>角色定位<input v-model="character.role" /></label><label>外观描述<textarea v-model="character.appearance" rows="3" /></label><label>参考素材<select v-model="character.reference_asset_ids" multiple data-testid="story-character-assets"><option v-for="asset in assets" :key="asset.asset_id" :value="asset.asset_id">{{ asset.name }}</option><option v-for="assetId in character.reference_asset_ids.filter(value => !assets.some(asset => asset.asset_id === value))" :key="assetId" :value="assetId">{{ assetId }}（待核对）</option></select></label></article></template>
        <template v-if="selectedTab === 'scenes'"><article v-for="(scene, index) in content.scenes" :key="scene.scene_id" class="story-card" data-testid="story-scene"><div class="card-head"><strong>场景 {{ index + 1 }}</strong><button type="button" @click="content.scenes.splice(index, 1); edit()">移除场景</button></div><label>场景名称<input v-model="scene.name" /></label><label>场景描述<textarea v-model="scene.description" rows="3" /></label><label>光线<input v-model="scene.lighting" /></label><label>参考素材<select v-model="scene.reference_asset_ids" multiple data-testid="story-scene-assets"><option v-for="asset in assets" :key="asset.asset_id" :value="asset.asset_id">{{ asset.name }}</option><option v-for="assetId in scene.reference_asset_ids.filter(value => !assets.some(asset => asset.asset_id === value))" :key="assetId" :value="assetId">{{ assetId }}（待核对）</option></select></label></article></template>
        <template v-if="selectedTab === 'shots'"><article v-for="(shot, index) in content.shots" :key="shot.shot_id" class="story-card" data-testid="story-shot"><div class="card-head"><strong>分镜 {{ index + 1 }}</strong><button type="button" @click="content.shots.splice(index, 1); edit()">移除分镜</button></div><div class="story-grid"><label>所属章节<select v-model="shot.episode_id"><option value="">待选择</option><option v-for="episode in content.episodes" :key="episode.episode_id" :value="episode.episode_id">{{ episode.title || '未命名章节' }}</option></select></label><label>场景<select v-model="shot.scene_id"><option value="">待选择</option><option v-for="scene in content.scenes" :key="scene.scene_id" :value="scene.scene_id">{{ scene.name || '未命名场景' }}</option></select></label><label>时长（秒）<input v-model.number="shot.duration_seconds" type="number" min="0.1" step="0.1" /></label></div><div class="story-character-picker" data-testid="story-shot-characters"><span>出场角色</span><label v-for="character in content.characters" :key="character.character_id"><input type="checkbox" :checked="shot.character_ids.includes(character.character_id)" :value="character.character_id" @change="toggleCharacter(shot.character_ids, character.character_id, ($event.target as HTMLInputElement).checked)" />{{ character.name || '未命名角色' }}</label><span v-if="!content.characters.length" class="story-caption">先添加角色资料。</span></div><label>画面描述<textarea v-model="shot.visual_prompt" rows="3" /></label><label>镜头运动与动作<textarea v-model="shot.video_prompt" rows="3" /></label><label>对白<textarea v-model="shot.dialogue" rows="2" /></label><label>旁白<textarea v-model="shot.voiceover" rows="2" /></label><label>连续性要求<textarea v-model="shot.continuity" rows="2" /></label><label>素材引用<select v-model="shot.source_asset_ids" multiple data-testid="story-shot-assets"><option v-for="asset in assets" :key="asset.asset_id" :value="asset.asset_id">{{ asset.name }}</option><option v-for="assetId in shot.source_asset_ids.filter(value => !assets.some(asset => asset.asset_id === value))" :key="assetId" :value="assetId">{{ assetId }}（待核对）</option></select></label><section class="story-binding" :data-testid="`story-binding-${shot.shot_id}`" @input="editedBindings.add(shot.shot_id)" @change="editedBindings.add(shot.shot_id)"><h4>剪辑素材</h4><p>镜头目标 {{ shot.duration_seconds }} 秒 · 素材时长 {{ assetDuration(binding(shot.shot_id).assetId) }}</p><fieldset :disabled="!baseRevision || dirty || busy"><label>选择已保存的引用素材<select v-model="binding(shot.shot_id).assetId" :data-testid="`story-edit-asset-${shot.shot_id}`"><option value="">请选择剪辑素材</option><option v-for="asset in shotAssets(shot.shot_id)" :key="asset.asset_id" :value="asset.asset_id">{{ asset.name }}</option></select></label><div class="story-grid"><label>素材起点（秒）<input v-model="binding(shot.shot_id).start" type="number" min="0" step="0.1" placeholder="填写起点" :data-testid="`story-edit-start-${shot.shot_id}`" /></label><label>素材终点（秒）<input v-model="binding(shot.shot_id).end" type="number" min="0" step="0.1" placeholder="填写终点" :data-testid="`story-edit-end-${shot.shot_id}`" /></label></div></fieldset><p v-if="dirty">保存草稿后可选择素材区间。</p></section></article></template>
        <p v-if="!content[selectedTab].length" class="story-caption">添加{{ tabs.find(tab => tab.id === selectedTab)?.label }}，逐项整理草稿。</p>
        <button type="button" class="story-button" data-testid="story-add-item" @click="addItem">添加{{ tabs.find(tab => tab.id === selectedTab)?.label }}</button>
      </div>
      <details class="story-advanced"><summary @click="advanced === advancedBaseline && setAdvanced()">完整草稿内容</summary><p>集中编辑所有字段及素材引用。应用后同步到上方表单。</p><textarea v-model="advanced" rows="12" spellcheck="false" data-testid="story-full-content" /><button type="button" class="story-button" data-testid="story-apply-content" @click="applyAdvanced">应用完整内容</button></details>
    </fieldset>
    <StoryShotGenerationPanel
      v-if="store.sessionId"
      :session-id="store.sessionId"
      :story-id="baseStoryId"
      :story-revision="baseRevision"
      :shots="savedShots"
      :dirty="dirty"
      :parent-busy="busy"
      :generations="storyGenerations"
      :pending-confirmations="store.pendingConfirmations"
      :current-bindings="currentBindings"
      @confirmation-created="generationId => emit('confirmation-created', generationId)"
    />
    <section class="story-preparation" data-testid="story-preparation"><h3>内容准备</h3><p>{{ readiness.length ? `待补充：${readiness.join('、')}` : '剧本、角色、场景、分镜与素材引用已填写。' }}</p></section>
    <ul v-if="validation.length" class="story-validation" data-testid="story-validation"><li v-for="(issue, index) in validation" :key="index">{{ issue }}</li></ul>
    <section class="story-plan-preparation">
      <h3>准备剪辑方案</h3>
      <p class="story-caption">逐镜选择剪辑素材并填写起止区间，生成后在剪辑方案中继续核对参数。</p>
      <label v-if="currentPlan" class="story-replace"><input v-model="replaceExistingPlan" type="checkbox" data-testid="story-replace-plan" :disabled="busy" />替换当前剪辑方案 v{{ currentPlan.revision }}</label>
      <ul v-if="preparationIssues.length" class="story-validation" data-testid="story-plan-requirements"><li v-for="(issue, index) in preparationIssues" :key="index">{{ content.shots.findIndex(shot => shot.shot_id === issue.shot_id) >= 0 ? `分镜 ${content.shots.findIndex(shot => shot.shot_id === issue.shot_id) + 1}：` : '' }}{{ issue.message }}</li></ul>
      <button type="button" class="story-button primary" data-testid="story-prepare-plan" :disabled="busy || !store.sessionId || !baseRevision || dirty" @click="preparePlan">生成剪辑方案</button>
    </section>
    <footer class="story-actions"><button type="button" class="story-button primary" data-testid="story-save" :disabled="busy || !store.sessionId || (!dirty && baseRevision > 0)" @click="save">{{ busy ? '处理中…' : baseRevision ? '保存修改' : '创建草稿' }}</button><button type="button" class="story-button" data-testid="story-validate" :disabled="busy || !baseRevision || dirty || !store.sessionId" @click="validate">检查已保存草稿</button><button type="button" class="story-button" data-testid="story-reload" :disabled="busy || !store.sessionId" @click="reload">重载已保存草稿</button></footer>
  </section>
</template>

<style scoped>
.story-workspace { display: flex; flex-direction: column; gap: 12px; min-width: 0; color: var(--text-body); }
.story-header, .card-head, .story-actions, .story-meta, .story-tabs { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.story-header, .card-head { justify-content: space-between; }.story-header h2 { margin: 0; font-size: 16px; }.story-header p, .story-caption, .story-meta, .story-card p, .story-advanced p { font-size: 12px; color: var(--text-muted); }
.story-fields { min-width: 0; margin: 0; padding: 0; border: 0; display: flex; flex-direction: column; gap: 12px; }.story-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
label { display: flex; flex-direction: column; gap: 5px; min-width: 0; font-size: 12px; }input, textarea, select { box-sizing: border-box; width: 100%; min-width: 0; border: 1px solid var(--border); border-radius: 6px; padding: 8px; color: var(--text-body); background: var(--surface-card); font: inherit; }textarea { resize: vertical; line-height: 1.6; }
button { cursor: pointer; font: inherit; }.story-button, .story-tabs button, .card-head button { border: 1px solid var(--border); border-radius: 6px; background: var(--surface-card); color: var(--text-body); padding: 7px 10px; font-size: 12px; }button:disabled { cursor: default; opacity: .5; }.primary, .story-tabs [aria-selected="true"] { border-color: var(--brand); color: var(--primary-text); }
.story-list { display: flex; flex-direction: column; gap: 10px; }.story-card { min-width: 0; display: flex; flex-direction: column; gap: 8px; padding: 12px; border: 1px solid var(--border); border-radius: 8px; }.card-head strong { font-size: 13px; }.story-notice, .story-preparation { border: 1px solid var(--border); border-radius: 6px; padding: 10px; font-size: 12px; }.story-preparation h3 { margin: 0; font-size: 13px; }.story-error { color: var(--danger, #b45050); font-size: 12px; overflow-wrap: anywhere; }.story-advanced { min-width: 0; font-size: 12px; }.story-advanced summary { cursor: pointer; padding: 8px 0; }.story-advanced textarea { font-family: ui-monospace, monospace; margin-bottom: 8px; }.story-validation { font-size: 12px; overflow-wrap: anywhere; }.story-actions { padding-bottom: 8px; }
.story-character-picker { display: flex; flex-wrap: wrap; gap: 8px; font-size: 12px; }.story-character-picker > span:first-child { width: 100%; }.story-character-picker label { flex-direction: row; align-items: center; }.story-character-picker input { width: auto; }.story-header h2, .card-head strong, .story-preparation h3 { color: var(--text-title); }select[multiple] { min-height: 72px; }
.story-binding, .story-plan-preparation { padding: 10px; border: 1px solid var(--border); border-radius: 6px; }.story-binding h4, .story-plan-preparation h3 { margin: 0 0 8px; font-size: 13px; }.story-binding fieldset { border: 0; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 8px; min-width: 0; }.story-replace { flex-direction: row; align-items: center; margin-bottom: 10px; }.story-replace input { width: auto; }
@media (max-width: 680px) { .story-grid { grid-template-columns: minmax(0, 1fr); } }
</style>
