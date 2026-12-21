<script setup lang="ts">
import { computed, onMounted } from 'vue';
import { useRemixStore } from '@/stores/remix-store';
import {
  Sliders,
  Folder,
  Zap,
  ZoomIn,
  Shuffle,
  AlertCircle,
  PlayCircle,
  Loader2,
} from 'lucide-vue-next';

const remixStore = useRemixStore();

// 默认输出目录取设置页「输出目录」；用户已手动填写则不覆盖
onMounted(() => {
  void remixStore.loadDefaultOutputDir();
});

const presetRatios = [
  { label: '9:16 竖屏 (短视频)', width: 1080, height: 1920 },
  { label: '16:9 横屏 (中长视频)', width: 1920, height: 1080 },
  { label: '1:1 正方形 (电商主图)', width: 1080, height: 1080 },
];

const currentRatioKey = computed(() => {
  const { width, height } = remixStore.options;
  return `${width}x${height}`;
});

function selectRatio(w: number, h: number) {
  remixStore.options.width = w;
  remixStore.options.height = h;
}
</script>

<template>
  <div class="remix-form-card glass-card">
    <div class="form-header">
      <div class="header-left">
        <Sliders :size="18" class="header-icon" />
        <h3 class="header-title">混剪策略与输出配置</h3>
      </div>
      <div v-if="!remixStore.isCapabilityAvailable" class="capability-alert">
        <AlertCircle :size="14" />
        <span>{{ remixStore.capabilityUnavailableReason || '混剪引擎不可用' }}</span>
      </div>
    </div>

    <div class="form-body">
      <!-- 智能策略开关组 -->
      <div class="section-title">智能剪辑策略</div>
      <div class="switch-grid">
        <!-- 黄金三秒 -->
        <label class="switch-card" :class="{ active: remixStore.options.golden_three_seconds }">
          <div class="switch-info">
            <div class="switch-title">
              <Zap :size="15" class="icon-accent" />
              <span>黄金前三秒</span>
            </div>
            <div class="switch-desc">首镜控制在 3 秒内，并添加轻微推近与音频淡入</div>
          </div>
          <input
            v-model="remixStore.options.golden_three_seconds"
            type="checkbox"
            class="hidden-checkbox"
          />
          <div class="custom-toggle"></div>
        </label>

        <!-- 镜头乱序 -->
        <label class="switch-card" :class="{ active: remixStore.options.shuffle_shots }">
          <div class="switch-info">
            <div class="switch-title">
              <Shuffle :size="15" class="icon-accent" />
              <span>镜头智能乱序</span>
            </div>
            <div class="switch-desc">打散片段重组，批量生成多条不重样原创成片</div>
          </div>
          <input
            v-model="remixStore.options.shuffle_shots"
            type="checkbox"
            class="hidden-checkbox"
          />
          <div class="custom-toggle"></div>
        </label>

        <!-- 微变焦 -->
        <label class="switch-card" :class="{ active: remixStore.options.micro_zoom }">
          <div class="switch-info">
            <div class="switch-title">
              <ZoomIn :size="15" class="icon-accent" />
              <span>微变焦防重</span>
            </div>
            <div class="switch-desc">缓慢推拉缩放，打破画面像素静态比对去重</div>
          </div>
          <input
            v-model="remixStore.options.micro_zoom"
            type="checkbox"
            class="hidden-checkbox"
          />
          <div class="custom-toggle"></div>
        </label>
      </div>

      <!-- 分辨率与画幅 -->
      <div class="section-title">画面比例与分辨率</div>
      <div class="ratio-chips">
        <button
          v-for="r in presetRatios"
          :key="`${r.width}x${r.height}`"
          type="button"
          class="ratio-chip"
          :class="{ active: currentRatioKey === `${r.width}x${r.height}` }"
          @click="selectRatio(r.width, r.height)"
        >
          <span>{{ r.label }}</span>
          <span class="ratio-dim">({{ r.width }}×{{ r.height }})</span>
        </button>
      </div>
      <div v-if="remixStore.validationErrors.dimensions" class="form-error mt-1">
        {{ remixStore.validationErrors.dimensions }}
      </div>

      <!-- 参数栅格：时长、帧率、出片数 -->
      <div class="params-grid">
        <div class="field-item">
          <label class="field-label">目标成片时长 (秒)</label>
          <input
            v-model.number="remixStore.options.target_duration_seconds"
            type="number"
            min="1"
            max="900"
            class="input-field"
            :class="{ 'has-error': remixStore.validationErrors.target_duration }"
          />
          <div v-if="remixStore.validationErrors.target_duration" class="form-error">
            {{ remixStore.validationErrors.target_duration }}
          </div>
        </div>

        <div class="field-item">
          <label class="field-label">输出帧率 (FPS)</label>
          <select v-model.number="remixStore.options.fps" class="input-field" :class="{ 'has-error': remixStore.validationErrors.fps }">
            <option :value="30">30 FPS (推荐网络传播)</option>
            <option :value="60">60 FPS (高流畅超清)</option>
          </select>
          <div v-if="remixStore.validationErrors.fps" class="form-error">
            {{ remixStore.validationErrors.fps }}
          </div>
        </div>

        <div class="field-item">
          <label class="field-label">生成成片数量 (条)</label>
          <input
            v-model.number="remixStore.options.output_count"
            type="number"
            min="1"
            max="20"
            class="input-field"
            :class="{ 'has-error': remixStore.validationErrors.output_count }"
          />
          <div v-if="remixStore.validationErrors.output_count" class="form-error">
            {{ remixStore.validationErrors.output_count }}
          </div>
        </div>
      </div>

      <!-- 输出目录选择 -->
      <div class="output-dir-section">
        <label class="field-label">输出保存目录</label>
        <div class="dir-input-group">
          <input
            v-model="remixStore.outputDir"
            type="text"
            class="input-field"
            :class="{ 'has-error': remixStore.validationErrors.output_dir }"
            placeholder="请选择输出保存文件夹..."
          />
          <button class="btn btn-secondary" @click="remixStore.pickOutputDir()">
            <Folder :size="16" />
            <span>浏览目录</span>
          </button>
        </div>
        <div v-if="remixStore.validationErrors.output_dir" class="form-error">
          {{ remixStore.validationErrors.output_dir }}
        </div>
      </div>
    </div>

    <!-- 底部提交操作 -->
    <div class="form-footer">
      <div v-if="remixStore.validationErrors.assets" class="asset-error-tip">
        <AlertCircle :size="15" />
        <span data-testid="asset-error-tip">
          {{ remixStore.validationErrors.assets }}<template v-if="remixStore.orderedAssetIds.length === 0">。去上方「混剪素材序列」点「导入视频」或「选择文件夹」，也可以把视频直接拖进去</template>
        </span>
      </div>
      <button
        class="btn btn-primary submit-btn"
        :disabled="remixStore.isSubmitting || !remixStore.isCapabilityAvailable"
        @click="remixStore.submitTask()"
      >
        <Loader2 v-if="remixStore.isSubmitting" class="spin-icon" :size="18" />
        <PlayCircle v-else :size="18" />
        <span>{{ remixStore.isSubmitting ? '正在提交生成任务...' : '立即提交批量混剪任务' }}</span>
      </button>
    </div>
  </div>
</template>

<style scoped>
.remix-form-card {
  padding: 18px 20px;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.form-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--border-subtle);
}

.header-left {
  display: flex;
  align-items: center;
  gap: 8px;
}

.header-icon {
  color: var(--primary);
}

.header-title {
  font-size: 15px;
  font-weight: 600;
  color: var(--text-hero);
}

.capability-alert {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 11px;
  color: var(--danger-text);
  background: var(--danger-light);
  padding: 3px 8px;
  border-radius: 6px;
}

.form-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.section-title {
  font-size: 12px;
  font-weight: 600;
  color: var(--text-muted);
  text-transform: uppercase;
  letter-spacing: 0.5px;
}

.switch-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 10px;
}

.switch-card {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 14px;
  border-radius: var(--radius-md);
  border: 1px solid var(--border);
  background: var(--surface-alt);
  cursor: pointer;
  transition: all 0.2s ease;
}

.switch-card:hover {
  border-color: var(--border-light);
  background: var(--hover-bg);
}

.switch-card.active {
  background: var(--primary-light);
  border-color: var(--primary-border);
}

.switch-info {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.switch-title {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  font-weight: 600;
  color: var(--text-hero);
}

.icon-accent {
  color: var(--primary);
}

.switch-desc {
  font-size: 11px;
  color: var(--text-muted);
}

.hidden-checkbox {
  display: none;
}

.custom-toggle {
  width: 36px;
  height: 20px;
  border-radius: 10px;
  background: var(--border-light);
  position: relative;
  transition: background 0.2s ease;
  flex-shrink: 0;
}

.custom-toggle::after {
  content: '';
  position: absolute;
  top: 2px;
  left: 2px;
  width: 16px;
  height: 16px;
  border-radius: 50%;
  background: #ffffff;
  transition: transform 0.2s cubic-bezier(0.16, 1, 0.3, 1);
  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.2);
}

.switch-card.active .custom-toggle {
  background: var(--primary);
}

.switch-card.active .custom-toggle::after {
  transform: translateX(16px);
}

.ratio-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.ratio-chip {
  padding: 8px 14px;
  border-radius: var(--radius-md);
  border: 1px solid var(--border);
  background: var(--surface-alt);
  color: var(--text-title);
  font-size: 12px;
  cursor: pointer;
  display: flex;
  align-items: center;
  gap: 6px;
  transition: all 0.15s ease;
}

.ratio-chip:hover {
  background: var(--hover-bg);
}

.ratio-chip.active {
  background: var(--primary);
  color: #ffffff;
  border-color: var(--primary);
  font-weight: 600;
}

.ratio-dim {
  opacity: 0.75;
  font-size: 11px;
}

.params-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
  gap: 12px;
}

.field-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.field-label {
  font-size: 12px;
  font-weight: 500;
  color: var(--text-sub);
}

.output-dir-section {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.dir-input-group {
  display: flex;
  gap: 8px;
}

.form-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding-top: 12px;
  border-top: 1px solid var(--border-subtle);
}

.asset-error-tip {
  display: flex;
  align-items: center;
  gap: 6px;
  color: var(--danger);
  font-size: 12px;
}

.submit-btn {
  margin-left: auto;
  height: 42px;
  padding: 0 24px;
  font-size: 14px;
  font-weight: 600;
}

.spin-icon {
  animation: spin 1s linear infinite;
}

@keyframes spin {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}
</style>
