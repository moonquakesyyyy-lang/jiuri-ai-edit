<script setup lang="ts">
import { onMounted, onBeforeUnmount } from 'vue';
import { useAgentStore } from '@/stores/agent-store';
const agentStore = useAgentStore();
onMounted(() => { void agentStore.initialize(); });
onBeforeUnmount(() => agentStore.stopPolling());
import AgentPromptInput from '@/components/agent/AgentPromptInput.vue';
import AgentPlanViewer from '@/components/agent/AgentPlanViewer.vue';
</script>

<template>
  <div class="view-container">
    <div class="view-header">
      <h1 class="page-title">AI Agent 智能剪辑规划</h1>
      <p class="page-desc">
        接入大模型认知中枢，根据爆款痛点分析、商品卖点与目标时长，智能编排黄金前三秒及结构化分镜头方案，并一键回填至混剪渲染。
      </p>
    </div>

    <div class="agent-layout">
      <AgentPromptInput />
      <AgentPlanViewer />
    </div>
  </div>
</template>

<style scoped>
.view-container {
  display: flex;
  flex-direction: column;
  gap: 16px;
  height: 100%;
  overflow-y: auto;
  padding-right: 4px;
}

.view-header {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.page-title {
  font-size: 18px;
  font-weight: 700;
  color: var(--text-hero);
}

.page-desc {
  font-size: 12.5px;
  color: var(--text-muted);
  line-height: 1.5;
}

.agent-layout {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
</style>
