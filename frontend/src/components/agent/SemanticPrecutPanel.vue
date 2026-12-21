<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { useAgentSessionStore } from '@/stores/agent-session-store';
import type { SemanticReviewRecord } from '@/types/precut';

const props = defineProps<{ active?: boolean; assetId?: string }>();
const store = useAgentSessionStore();
const emit = defineEmits<{ 'confirmation-created': [reviewId: string]; 'preview-position': [assetId: string, start: number] }>();
const clientRequestId = () => `semantic_${globalThis.crypto?.randomUUID?.() ?? `${Date.now()}_${Math.random().toString(36).slice(2)}`}`;
const busy = ref('');
const error = ref('');
const status = ref('');
const selectedReviewId = ref('');
const sessionId = computed(() => store.snapshot?.session.session_id === store.sessionId ? store.sessionId : '');
const precut = computed(() => sessionId.value ? store.snapshot?.precut_draft ?? null : null);
const subtitle = computed(() => sessionId.value ? store.snapshot?.subtitle_draft ?? null : null);
const reviews = computed<SemanticReviewRecord[]>(() => sessionId.value ? store.snapshot?.semantic_reviews ?? [] : []);
const currentReview = computed(() => reviews.value.find(item => item.review_id === selectedReviewId.value) ?? null);
const draft = ref<SemanticReviewRecord | null>(null);
let generation = 0;
const semanticCandidates = computed(() => precut.value?.candidates.filter(item => item.source === 'semantic') ?? []);
const pendingConfirmation = computed(() => (store.pendingConfirmations ?? []).find(item =>
  item.action === 'precut_semantic_analysis' && item.args.review_id === currentReview.value?.review_id && item.state === 'pending') ?? null);
const currentAssetId = computed(() => props.assetId || precut.value?.asset_id || '');
const canPrepare = computed(() => Boolean(sessionId.value && currentAssetId.value && subtitle.value
  && currentAssetId.value === subtitle.value.asset_id && !busy.value && !store.running
  && subtitle.value.revision > 0));
const reviewStateLabel = computed(() => draft.value ? ({ pending_confirmation: '待确认', running: '进行中',
  succeeded: '已完成', failed: '失败', interrupted: '已中断', rejected: '已取消' }[draft.value.state]) : '');

watch(() => store.sessionId, () => {
  generation += 1; busy.value = ''; selectedReviewId.value = ''; draft.value = null; error.value = ''; status.value = '';
}, { flush: 'sync' });
watch(reviews, values => {
  if (!values.some(item => item.review_id === selectedReviewId.value)) selectedReviewId.value = values[0]?.review_id ?? '';
  if (selectedReviewId.value) draft.value = values.find(item => item.review_id === selectedReviewId.value) ?? null;
  else draft.value = null;
}, { immediate: true, deep: true });

watch(() => [props.active, draft.value?.state, draft.value?.review_id] as const,
  ([active, state, reviewId], _old, onCleanup) => {
    if (!active || state !== 'running' || !reviewId) return;
    const timer = setInterval(() => { void observe(reviewId); }, 1500);
    onCleanup(() => clearInterval(timer));
  });

function ensure(result: any) {
  if (result?.ok === false) throw new Error(String(result.result?.message || '语义审查未完成，请重试。'));
  return result?.result ?? {};
}
async function prepare() {
  if (!canPrepare.value || !currentAssetId.value || !subtitle.value) return;
  const sid = sessionId.value; const token = generation;
  busy.value = 'prepare'; error.value = ''; status.value = '';
  try {
    const result = ensure(await store.callTool('prepare_semantic_review', {
      asset_id: currentAssetId.value,
      subtitle_revision: subtitle.value.revision,
      base_revision: precut.value?.revision ?? 0,
      client_request_id: clientRequestId(),
    }));
    if (sid !== sessionId.value || token !== generation) return;
    selectedReviewId.value = String(result.semantic_review?.review_id || '');
    if (!result.semantic_review) throw new Error('语义审查摘要缺失，请重新读取当前会话。');
    draft.value = result.semantic_review;
    await store.refresh();
    if (sid !== sessionId.value || token !== generation) return;
    if (result.confirmation && draft.value) emit('confirmation-created', draft.value.review_id);
    status.value = result.requires_confirmation ? '已准备模型、字幕版本和费用核对单。' : '已读取本次语义分析。';
  } catch (cause) { if (sid === sessionId.value && token === generation) error.value = (cause as Error).message; }
  finally { if (sid === sessionId.value && token === generation) busy.value = ''; }
}
async function observe(reviewId = draft.value?.review_id) {
  if (!reviewId || busy.value) return;
  const sid = sessionId.value; const token = generation;
  busy.value = 'observe'; error.value = ''; status.value = '';
  try {
    const result = ensure(await store.callTool('observe_semantic_review', { review_id: reviewId }));
    if (sid !== sessionId.value || token !== generation) return;
    if (result.semantic_review) draft.value = result.semantic_review;
    if (result.precut_draft) await store.refresh();
    if (sid !== sessionId.value || token !== generation) return;
    status.value = '已查询语义候选进度。';
  } catch (cause) { if (sid === sessionId.value && token === generation) error.value = (cause as Error).message; }
  finally { if (sid === sessionId.value && token === generation) busy.value = ''; }
}
function locateConfirmation(reviewId: string) {
  const confirmation = pendingConfirmation.value;
  if (!confirmation || confirmation.args.review_id !== reviewId) return;
  emit('confirmation-created', reviewId);
}
async function decide(candidateId: string, decision: 'accept' | 'reject' | 'pending') {
  if (!precut.value || busy.value) return;
  const sid = sessionId.value; const token = generation;
  busy.value = candidateId; error.value = ''; status.value = '';
  try {
    ensure(await store.callTool('decide_precut_candidates', {
      base_revision: precut.value.revision,
      decisions: [{ candidate_id: candidateId, decision }],
      client_request_id: clientRequestId(),
    }));
    if (sid !== sessionId.value || token !== generation) return;
    await store.refresh();
    if (sid !== sessionId.value || token !== generation) return;
    status.value = decision === 'accept' ? '已采纳本条建议。' : decision === 'reject' ? '已保留本条字幕。' : '已撤销本条选择。';
  } catch (cause) { if (sid === sessionId.value && token === generation) error.value = (cause as Error).message; }
  finally { if (sid === sessionId.value && token === generation) busy.value = ''; }
}
</script>

<template>
  <section class="semantic-precut" data-testid="semantic-precut-panel">
    <header><div><h3>重复与赘词候选</h3><p>引用完整字幕原文，逐项核对后再用于精剪。</p></div><span v-if="precut">精剪 v{{ precut.revision }}</span></header>
    <p v-if="!subtitle" class="semantic-note">请先在当前视频保存字幕，再生成语义候选。</p>
    <p v-else-if="subtitle.asset_id !== currentAssetId" class="semantic-note">字幕与当前精剪视频不匹配，请核对字幕来源。</p>
    <p v-if="error" class="semantic-error" role="alert" data-testid="semantic-precut-error">{{ error }}</p>
    <p v-if="status" role="status" data-testid="semantic-precut-status">{{ status }}</p>
    <button type="button" class="precut-button" data-testid="semantic-prepare" :disabled="!canPrepare" @click="prepare">
      {{ busy === 'prepare' ? '正在准备…' : '分析重复、赘词与重说' }}
    </button>
    <div v-if="draft" class="semantic-card" data-testid="semantic-review-card">
      <strong>分析 {{ reviewStateLabel }}</strong>
      <span>{{ draft.provider.profile || draft.provider.model }} · {{ draft.estimate.cue_count }} 条字幕 · {{ draft.estimate.text_chars }} 字 · {{ draft.estimate.request_count }} 次模型请求</span>
      <span>服务商价格未知，请核对实际费用。</span>
      <p v-if="draft.error" class="semantic-error" role="alert">{{ draft.error.message }}</p>
      <button v-if="draft.state === 'running'" type="button" class="precut-button" data-testid="semantic-observe" :disabled="Boolean(busy)" @click="observe()">查询进度</button>
    </div>
    <section v-if="semanticCandidates.length" class="semantic-candidates" data-testid="semantic-candidates">
      <p v-if="semanticCandidates.some(item => item.stale)" class="semantic-error" data-testid="semantic-stale">字幕已更新，语义候选过期；请重新分析后再采纳。</p>
      <article v-for="candidate in semanticCandidates" :key="candidate.candidate_id" class="semantic-item" :data-testid="`semantic-candidate-${candidate.candidate_id}`">
        <header><strong>{{ candidate.category === 'filler' ? '赘词候选' : candidate.category === 'repetition' ? '重复候选' : '口误重说候选' }}</strong><span>{{ candidate.stale ? '已过期' : candidate.decision === 'accept' ? '已采纳' : candidate.decision === 'reject' ? '已保留' : '待核对' }}</span></header>
        <p>建议核对 {{ candidate.start.toFixed(2) }}–{{ candidate.end.toFixed(2) }} 秒的完整字幕区间。</p>
        <blockquote v-for="(quote, index) in candidate.source_quotes" :key="`source-${index}`">原字幕：{{ quote }}</blockquote>
        <blockquote v-for="(quote, index) in candidate.kept_quotes" :key="`kept-${index}`">保留证据：{{ quote }}</blockquote>
        <p>{{ candidate.explanation }}</p>
        <div class="precut-actions">
          <button type="button" class="precut-button" :disabled="Boolean(busy) || Boolean(candidate.stale) || candidate.decision === 'accept'" @click="decide(candidate.candidate_id, 'accept')">采纳</button>
          <button type="button" class="precut-button" :disabled="Boolean(busy) || candidate.decision === 'reject'" @click="decide(candidate.candidate_id, 'reject')">保留</button>
          <button type="button" class="precut-button" :disabled="Boolean(busy) || candidate.decision === 'pending'" @click="decide(candidate.candidate_id, 'pending')">撤销</button>
          <button type="button" class="precut-button" @click="emit('preview-position', precut!.asset_id, candidate.start)">定位原片</button>
        </div>
      </article>
    </section>
    <div v-if="pendingConfirmation" class="semantic-fee-local" :data-confirmation-id="pendingConfirmation.confirmation_id">
      <button type="button" class="precut-button" data-testid="semantic-fee-focus" @click="locateConfirmation(draft!.review_id)">定位对话中的费用确认单</button>
      <small>模型价格未知，请先到服务商核对；确认卡批准后只发 1 次请求。</small>
    </div>
  </section>
</template>

<style scoped>
.semantic-card{display:flex;flex-direction:column;gap:5px;overflow-wrap:anywhere}
.precut-actions{display:flex;flex-wrap:wrap;gap:6px}.precut-button{display:inline-flex;align-items:center;padding:7px 10px;border:1px solid var(--border);border-radius:6px;background:var(--surface-card);color:var(--text-body);font:inherit;font-size:12px;cursor:pointer}.precut-button:disabled{opacity:.5;cursor:default}
.semantic-precut{display:flex;flex-direction:column;gap:9px;padding:12px;border:1px solid var(--border);border-radius:8px}.semantic-precut>header,.semantic-item>header{display:flex;align-items:center;justify-content:space-between;gap:8px}.semantic-precut h3{margin:0;font-size:13px}.semantic-precut p,.semantic-precut span,.semantic-precut small,.semantic-precut blockquote{font-size:11px;line-height:1.55;color:var(--text-muted)}.semantic-item{padding:10px;border:1px solid var(--border);border-radius:7px}.semantic-item blockquote{margin:5px 0;padding-left:8px;border-left:2px solid var(--brand);color:var(--text-body)}.semantic-candidates{display:flex;flex-direction:column;gap:8px}.semantic-error{color:var(--danger)}.semantic-fee-local{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
</style>
