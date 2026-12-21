<script setup lang="ts">
import AssetSelectorList from '@/components/remix/AssetSelectorList.vue';
import RemixStrategyForm from '@/components/remix/RemixStrategyForm.vue';
import AudioPostPanel from '@/components/remix/AudioPostPanel.vue';
</script>

<template>
  <div class="view-container">
    <div class="view-header">
      <div class="title-row">
        <h1 class="page-title">批量混剪</h1>
        <span class="mode-tag">FFmpeg 批量出片</span>
      </div>
      <p class="page-desc">
        导入素材后自由排序，配置黄金三秒、乱序重组与微变焦防重策略；成片音频在这里统一响度、压低 BGM、核对旁白完整度。
      </p>
    </div>

    <div class="workspace-split">
      <div class="split-col-left">
        <AssetSelectorList />
      </div>
      <div class="split-col-right">
        <RemixStrategyForm />
      </div>
    </div>

    <AudioPostPanel />
  </div>
</template>

<style scoped>
.view-container {
  display: flex;
  flex-direction: column;
  gap: 14px;
  /* 视图根是唯一滚动容器：父级 .content-viewport 用 flex 分配高度，
     这里必须 min-height: 0，否则子内容高的列会把容器撑高、滚动条不生效。
     原来写死 height: 100% 会让列被 flex 压缩，窄窗口横向溢出后整块被裁掉。 */
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  overflow-x: hidden;
  padding-right: 4px;
}

.view-header {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.title-row {
  display: flex;
  align-items: center;
  gap: 10px;
}

.page-title {
  font-size: 18px;
  font-weight: 700;
  color: var(--text-hero);
  margin: 0;
}

.mode-tag {
  font-size: 11px;
  padding: 2px 7px;
  border-radius: 4px;
  background: var(--surface-alt);
  color: var(--text-muted);
  border: 1px solid var(--border);
}

.page-desc {
  font-size: 12.5px;
  color: var(--text-muted);
  margin: 0;
}

.workspace-split {
  display: flex;
  gap: 16px;
  min-height: 460px;
  /* 不参与压缩：列按自身高度排版，整体滚动交给 .view-container */
  flex: 0 0 auto;
  align-items: flex-start;
  flex-wrap: wrap;
}

.split-col-left,
.split-col-right {
  /* 允许收缩 + 换行，而不是横向溢出被父容器裁掉 */
  flex: 1 1 380px;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.split-col-right {
  flex-basis: 420px;
}

/* 窄窗口：两栏改上下堆叠，避免「右栏看不见 / 像是盖住左栏」 */
@media (max-width: 1180px) {
  .workspace-split {
    flex-direction: column;
    align-items: stretch;
  }

  .split-col-left,
  .split-col-right {
    flex-basis: auto;
    width: 100%;
  }
}

</style>
