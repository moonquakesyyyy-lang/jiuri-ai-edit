<script setup lang="ts">
/**
 * 爆款复刻（推荐页，任务书 P5）。
 *
 * 默认进入 **Hypit 向导**：导入参考片 → 选模板 / 自动分析 → 放素材 → 填替换内容 → 预览 → 出片。
 * 原来的「逐镜复刻」降级成第二个选项卡「快速模式（不用 Hypit）」，Hypit 不可用时由用户
 * 自己点「改用快速模式」切过去 —— **不静默降级**（P5 第 3 条）。
 *
 * 「专家模式」（HypitView，工程门禁）入口收进标题行右侧的「⋯」菜单（P5 第 4 条）。
 */
import { onMounted, ref } from 'vue';
import { storeToRefs } from 'pinia';
import ReferencePlayer from '@/components/replicate/ReferencePlayer.vue';
import ReferenceAnalysisPanel from '@/components/replicate/ReferenceAnalysisPanel.vue';
import ShotMappingEditor from '@/components/replicate/ShotMappingEditor.vue';
import ProductFactGuardPanel from '@/components/replicate/ProductFactGuardPanel.vue';
import HypitWizard from '@/components/replicate/hypit/HypitWizard.vue';
import HypitStatusBanner from '@/components/replicate/hypit/HypitStatusBanner.vue';
import HypitMoreMenu from '@/components/replicate/hypit/HypitMoreMenu.vue';
import HypitAboutDialog from '@/components/replicate/hypit/HypitAboutDialog.vue';
import { useAppStore } from '@/stores/app-state';
import { useReplicateStore } from '@/stores/replicate-store';
import { useVideoGenerationStore } from '@/stores/video-generation-store';
import { apiClient } from '@/services/api-client';
import type { HypitAvailability } from '@/types/api';
import { Sparkles, Zap, RotateCw } from 'lucide-vue-next';

const appStore = useAppStore();
const replicateStore = useReplicateStore();
const videoGeneration = useVideoGenerationStore();

/** 两个选项卡：1=Hypit 向导（默认，推荐）；2=快速模式（原逐镜复刻） */
const { subMode: activeSubMode } = storeToRefs(replicateStore);

const availability = ref<HypitAvailability | null>(null);
const checking = ref(false);
const aboutOpen = ref(false);

/** 查一次 Hypit 可用性（health 优先，老后端自动退回 status）。永不抛错。 */
async function refreshAvailability() {
  if (checking.value) return;
  checking.value = true;
  try {
    availability.value = await apiClient.resolveHypitAvailability();
  } catch (err) {
    // resolveHypitAvailability 自己已经兜底，这里只是最后一道保险：黄条永远能渲染
    availability.value = {
      ok: false,
      enabled: false,
      reason: (err as Error)?.message || '查不到爆款复刻环境状态',
      code: null,
      browser: null,
      healthAvailable: false,
    };
  } finally {
    checking.value = false;
  }
}

/** Hypit 不可用时用户主动切到快速模式（不自动切） */
function switchToQuickMode() {
  activeSubMode.value = 'quick';
  appStore.addToast({
    type: 'info',
    title: '已切到快速模式',
    message: '快速模式不用 Hypit，按参考片逐镜换素材出片',
  });
}

function openExpertMode() {
  appStore.currentView = 'hypit';
}

onMounted(() => {
  void refreshAvailability();
  void replicateStore.restoreDraftAssets();
  // 默认输出目录取设置页「输出目录」；用户已手动填写则不覆盖
  void replicateStore.loadDefaultOutputDir();
});
</script>

<template>
  <div class="view-container">
    <!-- 顶部标题与模式切换 -->
    <div class="view-header">
      <div class="title-row">
        <h1 class="page-title">爆款复刻</h1>
        <button v-if="videoGeneration.jobId || videoGeneration.pendingRequest || videoGeneration.target" class="btn btn-secondary btn-sm"
          type="button" data-testid="replicate-resume-video" @click="appStore.currentView = 'tools'">
          {{ videoGeneration.pendingRequest ? '恢复视频生成提交' : videoGeneration.jobId ? '查看视频生成任务' : '继续本镜生成' }}
        </button>

        <div class="mode-tabs" role="tablist" aria-label="爆款复刻模式">
          <button
            class="mode-tab-btn"
            :class="{ active: activeSubMode === 'hypit' }"
            type="button"
            role="tab"
            :aria-selected="activeSubMode === 'hypit'"
            data-testid="replicate-tab-hypit"
            @click="activeSubMode = 'hypit'"
          >
            <Sparkles :size="14" />
            <span>Hypit 智能复刻（推荐）</span>
          </button>
          <button
            class="mode-tab-btn"
            :class="{ active: activeSubMode === 'quick' }"
            type="button"
            role="tab"
            :aria-selected="activeSubMode === 'quick'"
            data-testid="replicate-tab-quick"
            @click="activeSubMode = 'quick'"
          >
            <Zap :size="14" />
            <span>快速模式（不用 Hypit）</span>
          </button>
        </div>

        <!-- 更多菜单：专家模式、关于 Hypit；不再占标题行主位 -->
        <HypitMoreMenu @open-expert="openExpertMode" @open-about="aboutOpen = true" />
      </div>
    </div>

    <!-- 商品事实卡 + 品牌/违禁词事实锚点闸 + VideoFormatter（可折叠清透面板） -->
    <ProductFactGuardPanel />

    <!-- Hypit 不可用：黄条说明原因 + 提供「改用快速模式」，不静默降级 -->
    <HypitStatusBanner
      v-if="activeSubMode === 'hypit' && availability && !availability.ok"
      :availability="availability"
      :checking="checking"
      @switch-quick="switchToQuickMode"
      @recheck="refreshAvailability"
    />

    <!-- 选项卡 1（默认）：Hypit 向导。套一层 KeepAlive 保住向导状态：
         去快速模式看一眼再切回来，已经选好的参考片、模板和填好的字段不会白填。 -->
    <KeepAlive>
      <HypitWizard
        v-if="activeSubMode === 'hypit'"
        :availability="availability"
        @switch-quick="switchToQuickMode"
      />
    </KeepAlive>

    <!-- 选项卡 2：快速模式（原逐镜复刻） -->
    <div v-if="activeSubMode !== 'hypit'" class="replicate-layout" data-testid="replicate-quick-mode">
      <div class="quick-note">
        <Zap :size="13" />
        <span>逐镜复刻：先拆镜头，再选素材或生成素材，预览确认后合成。</span>
        <button
          v-if="availability"
          class="note-link"
          type="button"
          :disabled="checking"
          @click="refreshAvailability"
        >
          <RotateCw :size="12" :class="{ 'spin-anim': checking }" />
          <span>重新检测 Hypit</span>
        </button>
      </div>
      <div class="player-wrapper">
        <ReferencePlayer />
      </div>
      <p v-if="replicateStore.restoringAssets" class="quick-note" role="status">正在恢复草稿素材…</p>
      <div v-if="replicateStore.restoreError" class="quick-note" role="alert">
        <span>{{ replicateStore.restoreError }}</span>
        <button class="btn btn-secondary btn-sm" type="button"
          :disabled="replicateStore.restoringAssets" @click="replicateStore.restoreDraftAssets()">重试读取素材</button>
      </div>
      <!-- 深度拆解：参考片逐镜拆解入口（不可用时按钮禁用并原文显示原因，不弹窗） -->
      <div class="analysis-wrapper">
        <ReferenceAnalysisPanel />
      </div>
      <div class="editor-wrapper">
        <ShotMappingEditor />
      </div>
    </div>

    <HypitAboutDialog :open="aboutOpen" @close="aboutOpen = false" />
  </div>
</template>

<style scoped>
.view-container {
  display: flex;
  flex-direction: column;
  gap: 12px;
  height: 100%;
  overflow-y: auto;
  padding-right: 4px;
}

.view-header {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.title-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.page-title {
  font-size: 18px;
  font-weight: 700;
  color: var(--text-hero);
  margin: 0;
}

.title-row .mode-tabs {
  margin-left: auto;
}

.mode-tabs {
  display: flex;
  background: var(--surface-muted);
  border-radius: var(--radius-md);
  padding: 3px;
  border: 1px solid var(--border);
  gap: 4px;
}

.mode-tab-btn {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 5px 12px;
  font-family: inherit;
  font-size: 12px;
  border-radius: var(--radius-sm);
  background: none;
  border: none;
  color: var(--text-muted);
  cursor: pointer;
  transition: all 0.15s;
}

.mode-tab-btn.active {
  background: var(--surface-card);
  color: var(--primary);
  font-weight: 600;
  box-shadow: var(--shadow-sm);
}

.page-desc {
  font-size: 12px;
  color: var(--text-muted);
  margin: 0;
  line-height: 1.5;
}

.replicate-layout {
  display: flex;
  flex-direction: column;
  gap: 16px;
  flex: 1;
}

.quick-note {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 8px 12px;
  font-size: 11.5px;
  color: var(--text-sub);
  border-radius: var(--radius-md);
  background: var(--surface-alt);
  border: 1px solid var(--border-subtle);
}

.note-link {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  margin-left: auto;
  padding: 2px 6px;
  font-family: inherit;
  font-size: 11px;
  border: none;
  background: transparent;
  color: var(--primary);
  cursor: pointer;
}

.note-link:disabled {
  opacity: 0.6;
  cursor: default;
}

.player-wrapper {
  min-height: 280px;
}

.analysis-wrapper {
  flex: 0 0 auto;
}

.editor-wrapper {
  flex: 1;
  min-height: 380px;
}

.spin-anim {
  animation: spin 1s linear infinite;
}

@keyframes spin {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}
</style>
