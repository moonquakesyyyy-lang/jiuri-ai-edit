<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue';
import { useAgentStore } from '@/stores/agent-store';
import {
  FileText,
  Clock,
  Sparkles,
  CheckCircle2,
  AlertCircle,
  Play,
  Layers,
} from 'lucide-vue-next';

const agentStore = useAgentStore();
const executing = ref(false);

/**
 * 规划/出片是长任务（后台轮询 1 秒一次，超时上限 10 / 30 分钟），原来只有转圈和日志。
 * 显示已等待秒数，用户能分清「还在跑」和「已经卡住」；任务结束立刻归零并停表。
 */
const waitedSeconds = ref(0);
let waitTimer: ReturnType<typeof setInterval> | null = null;

watch(() => agentStore.isBusy, (busy) => {
  if (waitTimer) clearInterval(waitTimer);
  waitTimer = null;
  waitedSeconds.value = 0;
  if (!busy) return;
  const since = Date.now();
  waitTimer = setInterval(() => {
    waitedSeconds.value = Math.floor((Date.now() - since) / 1000);
  }, 1000);
}, { immediate: true });

onBeforeUnmount(() => {
  if (waitTimer) clearInterval(waitTimer);
  waitTimer = null;
});

async function handleExecute() {
  executing.value = true;
  try {
    await agentStore.executeCurrentPlan();
  } finally {
    executing.value = false;
  }
}
</script>

<template>
  <div class="agent-viewer-card glass-card">
    <!-- 规划中状态 -->
    <div v-if="agentStore.isBusy" class="planning-state">
      <div class="state-header">
        <Sparkles :size="20" class="spin-icon" />
        <span class="state-title">
          {{ agentStore.status === 'executing' ? '后台正在执行成片任务…' : '大语言模型正在规划分镜…' }}
          <span v-if="waitedSeconds > 0" class="state-elapsed">· 已等待 {{ waitedSeconds }} 秒</span>
        </span>
      </div>
      <div class="log-stream">
        <div v-for="(log, idx) in agentStore.statusLog" :key="idx" class="log-item">
          <span class="log-dot"></span>
          <span>{{ log }}</span>
        </div>
      </div>
    </div>

    <!-- 方案展示 -->
    <div v-else-if="agentStore.status === 'finished' && agentStore.planResult" class="result-state">
      <div class="result-header">
        <div class="header-main">
          <Sparkles :size="18" class="spark-icon" />
          <h3 class="plan-title">{{ agentStore.planResult.title || '智能分镜策划方案' }}</h3>
        </div>
        <div class="plan-meta-tags">
          <span class="meta-pill">
            <Clock :size="12" />
            <span>{{ agentStore.planResult.total_duration_seconds }} 秒</span>
          </span>
          <span v-if="agentStore.planResult.scenes" class="meta-pill">
            <Layers :size="12" />
            <span>{{ agentStore.planResult.scenes.length }} 个分镜</span>
          </span>
        </div>
      </div>

      <!-- 创作设计理由 -->
      <div v-if="agentStore.planResult.rationale" class="rationale-box">
        <div class="rationale-label">分镜编排逻辑与核心节奏：</div>
        <div class="rationale-text">{{ agentStore.planResult.rationale }}</div>
      </div>

      <!-- 真实分镜头列表 -->
      <div class="scenes-table-wrapper custom-scroll">
        <table class="scenes-table">
          <thead>
            <tr>
              <th style="width: 50px">序号</th>
              <th style="width: 140px">分镜标题</th>
              <th style="width: 70px">时长</th>
              <th>画面视觉意图</th>
              <th>口播 / 解说文案</th>
              <th style="width: 100px">推荐转场</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="scene in agentStore.planResult.scenes" :key="scene.index">
              <td class="col-num">#{{ scene.index }}</td>
              <td class="col-title">{{ scene.title }}</td>
              <td class="col-dur">{{ scene.duration.toFixed(1) }}s</td>
              <td class="col-visual">{{ scene.visual_intent }}</td>
              <td class="col-voice">“{{ scene.voiceover }}”</td>
              <td class="col-fx">
                <span class="fx-tag">{{ scene.recommended_effect || '自然平切' }}</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <!-- 底部执行栏 -->
      <div class="viewer-footer">
        <div class="footer-note">
          <CheckCircle2 :size="14" class="check-icon" />
          <span>确认方案后，点击右侧按钮下发任务至原版渲染队列合成最终成片</span>
        </div>
        <button
          class="btn btn-primary execute-btn"
          :disabled="executing || agentStore.isBusy"
          @click="handleExecute"
        >
          <Play :size="15" />
          <span>{{ executing ? '成片任务提交中...' : '一键执行并出片' }}</span>
        </button>
      </div>
    </div>

    <!-- 异常状态 -->
    <div v-else-if="agentStore.status === 'error' || agentStore.status === 'cancelled'" class="error-state">
      <AlertCircle :size="36" class="error-icon" />
      <div class="error-title">{{ agentStore.status === 'cancelled' ? '后台任务已取消' : 'Agent 请求未完成' }}</div>
      <div class="error-desc">{{ agentStore.errorMessage || '请检查模型密钥配置或本地网络' }}</div>
    </div>

    <!-- 待机空状态 -->
    <div v-else class="idle-state">
      <FileText :size="36" class="idle-icon" />
      <div class="idle-title">等待输入需求并生成规划</div>
      <div class="idle-desc">在上方输入创作意图，点击【生成 Agent 剪辑方案】即可由大模型智能编排全套分镜脚本</div>
    </div>
    <p v-if="agentStore.currentJobId">Job: {{ agentStore.currentJobId }}</p>
    <div v-if="agentStore.outputs.length"><p>后台输出文件：</p><p v-for="path in agentStore.outputs" :key="path">{{ path }}</p></div>
  </div>
</template>

<style scoped>
.agent-viewer-card {
  padding: 18px 20px;
  min-height: 260px;
  display: flex;
  flex-direction: column;
}

.planning-state,
.idle-state,
.error-state {
  margin: auto;
  text-align: center;
  padding: 30px;
  display: flex;
  flex-direction: column;
  align-items: center;
}

.spark-icon {
  color: var(--primary);
}

.result-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 12px;
}

.header-main {
  display: flex;
  align-items: center;
  gap: 8px;
}

.plan-title {
  font-size: 16px;
  font-weight: 700;
  margin: 0;
  color: var(--text-hero);
}

.plan-meta-tags {
  display: flex;
  gap: 8px;
}

.meta-pill {
  display: flex;
  align-items: center;
  gap: 4px;
  font-size: 11px;
  padding: 2px 8px;
  border-radius: 4px;
  background: var(--surface-muted);
  color: var(--text-muted);
  border: 1px solid var(--border);
}

.rationale-box {
  padding: 10px 14px;
  border-radius: 6px;
  background: var(--surface-muted);
  border: 1px solid var(--border);
  margin-bottom: 14px;
  font-size: 12px;
}

.rationale-label {
  font-weight: 600;
  color: var(--text-primary);
  margin-bottom: 2px;
}

.rationale-text {
  color: var(--text-muted);
  line-height: 1.4;
}

.scenes-table-wrapper {
  max-height: 280px;
  overflow-y: auto;
  border: 1px solid var(--border);
  border-radius: 8px;
  margin-bottom: 14px;
}

.scenes-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
  text-align: left;
}

.scenes-table th {
  background: var(--surface-muted);
  padding: 8px 10px;
  font-weight: 600;
  color: var(--text-muted);
  border-bottom: 1px solid var(--border);
}

.scenes-table td {
  padding: 8px 10px;
  border-bottom: 1px solid var(--border);
  color: var(--text-primary);
  vertical-align: top;
}

.col-num {
  font-family: monospace;
  color: var(--text-muted);
}

.col-title {
  font-weight: 600;
}

.col-dur {
  font-family: monospace;
  color: var(--primary);
}

.col-voice {
  color: #10b981;
  font-style: italic;
}

.fx-tag {
  font-size: 10px;
  padding: 2px 6px;
  border-radius: 3px;
  background: var(--primary-light);
  color: var(--primary);
}

.viewer-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-top: auto;
  padding-top: 10px;
  border-top: 1px dashed var(--border);
}

.footer-note {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--text-muted);
}

.check-icon {
  color: #10b981;
}

.execute-btn {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 8px 16px;
  font-weight: 600;
}

.log-stream {
  margin-top: 12px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  text-align: left;
}

.log-item {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--text-muted);
}

.log-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--primary);
}

.error-icon {
  color: #ef4444;
  margin-bottom: 8px;
}

.error-title {
  font-size: 14px;
  font-weight: 600;
  color: #ef4444;
  margin-bottom: 4px;
}

.error-desc {
  font-size: 12px;
  color: var(--text-muted);
}

.idle-icon {
  color: var(--text-muted);
  opacity: 0.5;
  margin-bottom: 8px;
}

.idle-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--text-primary);
  margin-bottom: 4px;
}

.idle-desc {
  font-size: 12px;
  color: var(--text-muted);
}

.spin-icon {
  animation: spin 1.2s linear infinite;
  color: var(--primary);
}

.state-elapsed {
  font-size: 11.5px;
  font-weight: 400;
  color: var(--text-muted);
}

@keyframes spin {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}
</style>
