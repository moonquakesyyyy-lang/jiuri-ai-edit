<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import {
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Copy,
  ShieldCheck,
  Sparkles,
  Wand2,
} from 'lucide-vue-next';
import {
  replicateFactApi,
  type FormattedVideoPrompt,
  type ProductFactCard,
  type ScriptAuditResult,
  type VideoFormatterMeta,
} from '@/services/replicate-fact-api';
import { useAppStore } from '@/stores/app-state';
import { useGenerationComposerStore } from '@/stores/generation-composer-store';

const appStore = useAppStore();
const composerStore = useGenerationComposerStore();

const expanded = ref(false);
const rawProductText = ref('');
const sourceTranscript = ref('');
const sourceBrandsInput = ref('');
const scriptText = ref('');

const factCard = ref<ProductFactCard | null>(null);
const auditResult = ref<ScriptAuditResult | null>(null);
const formatters = ref<VideoFormatterMeta[]>([
  { id: 'seedance', name: '豆包 Seedance', hint: '' },
  { id: 'kling', name: '可灵 Kling', hint: '' },
  { id: 'sora', name: 'OpenAI Sora', hint: '' },
  { id: 'veo', name: 'Google Veo', hint: '' },
  { id: 'hailuo', name: '海螺 MiniMax', hint: '' },
  { id: 'wan', name: '通义万相 Wan', hint: '' },
]);
const selectedFormatter = ref('seedance');
const shotVisual = ref('');
const shotDuration = ref(5);
const formattedPrompt = ref<FormattedVideoPrompt | null>(null);
const busy = ref(false);
const errorMsg = ref('');

const highlightedSegments = computed(() => {
  const txt = scriptText.value;
  const issues = auditResult.value?.issues ?? [];
  if (!txt || !issues.length) return [{ text: txt, issue: null }];
  const segs: Array<{ text: string; issue: (typeof issues)[number] | null }> = [];
  let cursor = 0;
  for (const iss of issues) {
    if (iss.start < cursor) continue;
    if (iss.start > cursor) {
      segs.push({ text: txt.slice(cursor, iss.start), issue: null });
    }
    segs.push({ text: txt.slice(iss.start, iss.end), issue: iss });
    cursor = iss.end;
  }
  if (cursor < txt.length) {
    segs.push({ text: txt.slice(cursor), issue: null });
  }
  return segs;
});

async function handleExtractCard() {
  busy.value = true;
  errorMsg.value = '';
  try {
    const known = sourceBrandsInput.value
      .split(/[,，、\s]+/)
      .map((s) => s.trim())
      .filter(Boolean);
    const res = await replicateFactApi.extractCard({
      raw_text: rawProductText.value,
      source_transcript: sourceTranscript.value,
      known_source_brands: known,
    });
    factCard.value = res.fact_card;
    if (res.fact_card.source_brands.length) {
      sourceBrandsInput.value = res.fact_card.source_brands.join('、');
    }
  } catch (err) {
    errorMsg.value = (err as Error).message || '提取商品事实卡失败';
  } finally {
    busy.value = false;
  }
}

async function handleAuditScript() {
  if (!scriptText.value.trim()) return;
  busy.value = true;
  errorMsg.value = '';
  try {
    const card: ProductFactCard = factCard.value || {
      schema_version: 1,
      product_name: '',
      brand: '',
      price_spec: '',
      audience: '',
      selling_points: [],
      evidences: [],
      custom_forbidden: [],
      source_brands: sourceBrandsInput.value
        .split(/[,，、\s]+/)
        .map((s) => s.trim())
        .filter(Boolean),
      source_claims: [],
    };
    auditResult.value = await replicateFactApi.auditScript(scriptText.value, card);
  } catch (err) {
    errorMsg.value = (err as Error).message || '校验改写脚本失败';
  } finally {
    busy.value = false;
  }
}

async function handleFormatPrompt() {
  busy.value = true;
  errorMsg.value = '';
  try {
    const card: ProductFactCard = factCard.value || {
      schema_version: 1,
      product_name: '待拍商品',
      brand: '',
      price_spec: '',
      audience: '',
      selling_points: [],
      evidences: [],
      custom_forbidden: [],
      source_brands: [],
      source_claims: [],
    };
    formattedPrompt.value = await replicateFactApi.formatVideoPrompt({
      formatter_id: selectedFormatter.value,
      fact_card: card,
      shot: {
        visual: shotVisual.value || scriptText.value.slice(0, 120),
        dialogue: scriptText.value.slice(0, 120),
        duration_sec: shotDuration.value,
        ratio: '9:16',
      },
    });
  } catch (err) {
    errorMsg.value = (err as Error).message || '拼装视频提示词失败';
  } finally {
    busy.value = false;
  }
}

function sendPromptToDirectGen() {
  if (!formattedPrompt.value) return;
  composerStore.setMode('video');
  composerStore.prompt = formattedPrompt.value.prompt;
  appStore.currentView = 'direct-gen';
}

async function copyPrompt() {
  if (!formattedPrompt.value) return;
  try {
    await navigator.clipboard.writeText(formattedPrompt.value.prompt);
    appStore.addToast({ type: 'success', title: '提示词已复制', duration: 1800 });
  } catch {
    // 忽略无剪贴板权限
  }
}

onMounted(async () => {
  try {
    const res = await replicateFactApi.listFormatters();
    if (res.formatters?.length) formatters.value = res.formatters;
  } catch {
    // 使用内置默认列表
  }
});
</script>

<template>
  <section class="fg-card" data-testid="product-fact-guard-panel">
    <button
      type="button"
      class="fg-header-btn"
      data-testid="fg-toggle-btn"
      :aria-expanded="expanded"
      @click="expanded = !expanded"
    >
      <div class="fg-title-group">
        <ShieldCheck :size="16" class="fg-shield" aria-hidden="true" />
        <strong>商品事实卡与违禁词锚点闸</strong>
        <span v-if="factCard?.product_name" class="fg-pill">{{ factCard.product_name }}</span>
        <span
          v-if="auditResult"
          class="fg-pill"
          :class="auditResult.passed ? 'ok' : 'danger'"
          data-testid="fg-audit-badge"
        >
          {{ auditResult.passed ? '脚本合规 100 分' : `命中 ${auditResult.summary.total} 处风险（${auditResult.score}分）` }}
        </span>
      </div>
      <ChevronUp v-if="expanded" :size="16" aria-hidden="true" />
      <ChevronDown v-else :size="16" aria-hidden="true" />
    </button>

    <div v-if="expanded" class="fg-body">
      <div class="fg-grid">
        <!-- 左列：步骤 1 商品事实卡提取 -->
        <div class="fg-col">
          <div class="fg-step-head">① 商品事实卡 & 原片品牌排查</div>
          <textarea
            v-model="rawProductText"
            rows="4"
            class="fg-input"
            data-testid="fg-product-input"
            placeholder="粘贴你的商品资料（商品名 / 品牌 / 价格 / 适用人群 / 卖点 / 禁用词）"
          />
          <input
            v-model="sourceBrandsInput"
            type="text"
            class="fg-input"
            data-testid="fg-source-brands"
            placeholder="原片第三方品牌（顿号/逗号分隔，改写时禁止残留）"
          />
          <button
            type="button"
            class="fg-btn"
            data-testid="fg-extract-btn"
            :disabled="busy || (!rawProductText.trim() && !sourceBrandsInput.trim())"
            @click="handleExtractCard"
          >
            <Wand2 :size="13" aria-hidden="true" />提取商品事实卡
          </button>

          <div v-if="factCard" class="fg-card-preview" data-testid="fg-card-summary">
            <div><strong>{{ factCard.product_name || '未命名商品' }}</strong> <span v-if="factCard.brand">· {{ factCard.brand }}</span></div>
            <div v-if="factCard.price_spec || factCard.audience" class="fg-meta-line">
              {{ [factCard.price_spec, factCard.audience].filter(Boolean).join(' · ') }}
            </div>
            <div v-if="factCard.source_brands.length" class="fg-warn-line">
              禁残留原片品牌：{{ factCard.source_brands.join('、') }}
            </div>
          </div>
        </div>

        <!-- 中列：步骤 2 事实锚点标红闸 -->
        <div class="fg-col">
          <div class="fg-step-head">② 改写脚本事实锚点标红闸</div>
          <textarea
            v-model="scriptText"
            rows="4"
            class="fg-input"
            data-testid="fg-script-input"
            placeholder="粘贴改写后的口播/分镜脚本，自动标红原片品牌残留、极限词与无依据背书"
          />
          <button
            type="button"
            class="fg-btn fg-btn-primary"
            data-testid="fg-audit-btn"
            :disabled="busy || !scriptText.trim()"
            @click="handleAuditScript"
          >
            <ShieldCheck :size="13" aria-hidden="true" />执行合规与事实校验
          </button>

          <div v-if="auditResult" class="fg-audit-box" data-testid="fg-audit-result">
            <div class="fg-highlighted-text">
              <template v-for="(seg, idx) in highlightedSegments" :key="idx">
                <mark v-if="seg.issue" class="fg-mark" :class="seg.issue.severity" :title="seg.issue.suggestion">
                  {{ seg.text }}
                </mark>
                <span v-else>{{ seg.text }}</span>
              </template>
            </div>
            <ul v-if="auditResult.issues.length" class="fg-issue-list">
              <li v-for="(iss, i) in auditResult.issues" :key="i">
                <AlertTriangle :size="12" aria-hidden="true" />
                <strong>[{{ iss.matched }}]</strong> {{ iss.suggestion }}
              </li>
            </ul>
            <p v-else class="fg-pass-line">
              <CheckCircle2 :size="13" aria-hidden="true" />未发现原片品牌残留或违禁极限词。
            </p>
          </div>
        </div>

        <!-- 右列：步骤 3 模型专属 VideoFormatter -->
        <div class="fg-col">
          <div class="fg-step-head">③ 目标视频模型提示词拼装（VideoFormatter）</div>
          <div class="fg-row">
            <select v-model="selectedFormatter" class="fg-input" data-testid="fg-formatter-select">
              <option v-for="f in formatters" :key="f.id" :value="f.id">{{ f.name }}</option>
            </select>
            <input v-model.number="shotDuration" type="number" min="4" max="15" class="fg-input fg-dur" />
          </div>
          <input
            v-model="shotVisual"
            type="text"
            class="fg-input"
            data-testid="fg-shot-visual"
            placeholder="本镜核心画面动作（留空自动引用脚本）"
          />
          <button
            type="button"
            class="fg-btn"
            data-testid="fg-format-btn"
            :disabled="busy"
            @click="handleFormatPrompt"
          >
            <Sparkles :size="13" aria-hidden="true" />生成模型专用提示词
          </button>

          <div v-if="formattedPrompt" class="fg-formatted-box" data-testid="fg-formatted-output">
            <p>{{ formattedPrompt.prompt }}</p>
            <div class="fg-row">
              <button type="button" class="fg-mini-btn" @click="copyPrompt">
                <Copy :size="12" aria-hidden="true" />复制
              </button>
              <button
                type="button"
                class="fg-mini-btn fg-mini-primary"
                data-testid="fg-send-direct-gen"
                @click="sendPromptToDirectGen"
              >
                <Sparkles :size="12" aria-hidden="true" />带入快速生成
              </button>
            </div>
          </div>
        </div>
      </div>
      <p v-if="errorMsg" class="fg-error" role="alert">{{ errorMsg }}</p>
    </div>
  </section>
</template>

<style scoped>
.fg-card {
  margin-bottom: 14px;
  border-radius: 14px;
  border: 1px solid rgba(15, 23, 42, 0.09);
  background: rgba(255, 255, 255, 0.94);
  overflow: hidden;
}
.fg-header-btn {
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 11px 14px;
  border: 0;
  background: transparent;
  color: #0f172a;
  font: inherit;
  font-size: 13px;
  cursor: pointer;
}
.fg-header-btn:hover { background: #f8fafc; }
.fg-title-group { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.fg-shield { color: #2563eb; }
.fg-pill {
  font-size: 11px;
  padding: 2px 8px;
  border-radius: 999px;
  background: #f1f5f9;
  color: #334155;
}
.fg-pill.ok { background: #dcfce7; color: #166534; }
.fg-pill.danger { background: #fee2e2; color: #b91c1c; font-weight: 600; }

.fg-body {
  padding: 12px 14px 14px;
  border-top: 1px solid rgba(15, 23, 42, 0.06);
}
.fg-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
}
.fg-col { display: flex; flex-direction: column; gap: 7px; }
.fg-step-head { font-size: 12px; font-weight: 650; color: #334155; }
.fg-input {
  width: 100%;
  box-sizing: border-box;
  padding: 7px 9px;
  border-radius: 9px;
  border: 1px solid rgba(15, 23, 42, 0.12);
  background: #ffffff;
  color: #0f172a;
  font: inherit;
  font-size: 12px;
  line-height: 1.5;
}
.fg-row { display: flex; gap: 6px; align-items: center; }
.fg-dur { width: 68px; flex-shrink: 0; }
.fg-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  height: 30px;
  padding: 0 11px;
  border-radius: 9px;
  border: 1px solid rgba(15, 23, 42, 0.12);
  background: #ffffff;
  color: #0f172a;
  font: inherit;
  font-size: 12px;
  font-weight: 550;
  cursor: pointer;
}
.fg-btn:hover:not(:disabled) { background: #f1f5f9; }
.fg-btn-primary { background: #0f172a; border-color: #0f172a; color: #ffffff; }
.fg-btn-primary:hover:not(:disabled) { background: #1e293b; }
.fg-btn:disabled { opacity: 0.45; cursor: not-allowed; }

.fg-card-preview,
.fg-audit-box,
.fg-formatted-box {
  padding: 9px 10px;
  border-radius: 10px;
  background: #f8fafc;
  border: 1px solid rgba(15, 23, 42, 0.07);
  font-size: 12px;
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.fg-meta-line { color: #64748b; font-size: 11.5px; }
.fg-warn-line { color: #b45309; font-size: 11.5px; }
.fg-highlighted-text { line-height: 1.65; color: #1e293b; white-space: pre-wrap; }
.fg-mark { padding: 0 3px; border-radius: 4px; font-weight: 600; }
.fg-mark.high { background: #fecaca; color: #991b1b; }
.fg-mark.medium { background: #fef08a; color: #854d0e; }
.fg-issue-list { margin: 4px 0 0; padding: 0; list-style: none; display: grid; gap: 4px; font-size: 11.5px; color: #991b1b; }
.fg-issue-list li { display: flex; align-items: flex-start; gap: 4px; }
.fg-pass-line { margin: 0; display: flex; align-items: center; gap: 5px; color: #166534; font-weight: 500; }
.fg-formatted-box p { margin: 0; line-height: 1.6; color: #0f172a; }
.fg-mini-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 26px;
  padding: 0 9px;
  border-radius: 7px;
  border: 1px solid rgba(15, 23, 42, 0.12);
  background: #ffffff;
  color: #1e293b;
  font: inherit;
  font-size: 11.5px;
  cursor: pointer;
}
.fg-mini-primary { background: #2563eb; border-color: #2563eb; color: #ffffff; }
.fg-error { margin: 8px 0 0; font-size: 12px; color: #dc2626; }

@media (max-width: 980px) {
  .fg-grid { grid-template-columns: 1fr; }
}
</style>
