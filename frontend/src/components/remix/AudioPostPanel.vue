<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue';
import { apiClient } from '@/services/api-client';
import { legacyApi } from '@/services/legacy-api';
import { desktopBridge } from '@/services/desktop-bridge';
import { useAppStore } from '@/stores/app-state';
import { useAssetStore } from '@/stores/asset-store';
import { useTaskStore } from '@/stores/task-store';
import type { TaskSnapshot } from '@/types/task';
import type { AudioPreset } from '@/types/api';
import type {
  AudioBgmFill,
  AudioPostApplied,
  AudioPostItem,
  AudioPostRequest,
  AudioPostResponse,
  AudioSilenceSegment,
  AudioSource,
} from '@/types/audio';
import {
  AlertCircle,
  Check,
  Download,
  FileAudio,
  FileVideo,
  FolderOpen,
  Loader2,
  Mic,
  Play,
  Plus,
  RefreshCw,
  Volume2,
  X,
} from 'lucide-vue-next';

const props = defineProps<{ taskId?: string; initialPreset?: 'original' | 'voice_clear' | 'voice_priority' }>();
const emit = defineEmits<{ (e: 'busy', value: boolean): void }>();
const appStore = useAppStore();
const assetStore = useAssetStore();

type Preset = 'original' | 'voice_clear' | 'voice_priority';

const presets: Array<{ id: Preset; label: string; hint: string }> = [
  { id: 'original', label: '原声保留', hint: '-16 LUFS · 不压 BGM' },
  { id: 'voice_clear', label: '人声优先', hint: '-16 LUFS · 目标压低 −12 dB' },
  { id: 'voice_priority', label: '旁白压场', hint: '-14 LUFS · 目标压低 −16 dB' },
];

const taskStore = useTaskStore();

const preset = ref<Preset>(props.initialPreset || 'voice_clear');
const normalize = ref(true);
const targetLufs = ref(-16);
const duckBgm = ref(true);
const duckLevel = ref(-12);
const bgmPath = ref('');
const bgmFill = ref<AudioBgmFill>('loop');
const narrationPath = ref('');
const validateVoice = ref(true);

// 入口：task = 当前混剪任务的成片（主入口）；file = 手选文件（次入口）
const source = ref<AudioSource>('task');
const taskId = ref('');
const taskProducts = ref<string[]>([]);
const taskLoading = ref(false);
const taskHint = ref('');

const paths = ref<string[]>([]);
const manualPath = ref('');
const running = ref(false);
const error = ref<string | null>(null);
const result = ref<AudioPostResponse | null>(null);
const catalog = ref<AudioPreset[]>([]);
const openSegments = ref<Record<string, boolean>>({});

const canRun = computed(() => {
  if (taskLoading.value || running.value) return false;
  if (source.value === 'task') return taskProducts.value.length > 0;
  return paths.value.length > 0;
});

const runCount = computed(() =>
  source.value === 'task' ? taskProducts.value.length : paths.value.length
);

const selectedLibraryPaths = computed(() =>
  assetStore.selectedAssets.map((a) => a.path).filter((p): p is string => !!p)
);

function applyPreset(id: Preset) {
  preset.value = id;
  const found = catalog.value.find((p) => p.id === id);
  if (found) {
    normalize.value = true;
    targetLufs.value = found.loudness_lufs;
    duckBgm.value = found.duck_bgm;
    duckLevel.value = found.duck_db || -12;
    validateVoice.value = found.validate_voice;
    return;
  }
  duckBgm.value = id !== 'original';
  targetLufs.value = id === 'voice_priority' ? -14 : -16;
  duckLevel.value = id === 'voice_priority' ? -16 : -12;
  validateVoice.value = id !== 'original';
}

function addPaths(incoming: string[]) {
  const merged = new Set(paths.value);
  for (const p of incoming) {
    const clean = (p || '').trim();
    if (clean) merged.add(clean);
  }
  paths.value = Array.from(merged);
}

function addManual() {
  addPaths([manualPath.value]);
  manualPath.value = '';
}

function addLibrary() {
  if (selectedLibraryPaths.value.length === 0) {
    appStore.addToast({ type: 'warning', title: '素材库还没有选中素材' });
    return;
  }
  addPaths(selectedLibraryPaths.value);
}

async function browseFiles() {
  try {
    const res = await legacyApi.fsPick('file', '选择要处理音频的文件');
    if (res?.path) addPaths([res.path]);
  } catch (err) {
    appStore.addToast({
      type: 'error',
      title: '文件选择失败',
      message: (err as Error).message,
    });
  }
}

function removePath(path: string) {
  paths.value = paths.value.filter((p) => p !== path);
}

function baseName(path: string): string {
  const parts = path.split(/[\\/]/);
  return parts[parts.length - 1] || path;
}

async function openOutput(path: string) {
  try { await desktopBridge.openPath(path); }
  catch (err) { error.value = `打开结果失败：${(err as Error).message}`; }
}

/**
 * 任务成片回显：走 `GET /api/v1/tasks/{id}` 快照（`result.output_files`），只读，
 * 不触发任何渲染。任务没成功就没有可后处理的成片——这里要说清楚，而不是给空列表。
 */
function applySnapshot(snap: TaskSnapshot) {
  taskId.value = snap.task_id;
  const files = snap.state === 'succeeded' ? (snap.result?.output_files ?? []) : [];
  taskProducts.value = files;
  if (snap.state !== 'succeeded') {
    taskHint.value = `任务 ${snap.task_id} 当前 ${snap.state}，没有可后处理的成片`;
  } else if (files.length === 0) {
    taskHint.value = `任务 ${snap.task_id} 已成功，但结果里没有成片路径`;
  } else {
    taskHint.value = `任务 ${snap.task_id} · succeeded · 成片 ${files.length} 个`;
  }
}

let loadRevision = 0;
async function loadTaskProducts(explicitId?: string) {
  const revision = ++loadRevision;
  taskLoading.value = true;
  taskProducts.value = [];
  taskHint.value = '';
  try {
    const wanted = (props.taskId || explicitId || taskId.value).trim();
    if (wanted) {
      const snap = await taskStore.refreshTask(wanted);
      if (revision !== loadRevision) return;
      if (!snap || snap.task_id !== wanted) throw new Error(`任务 ${wanted} 读取失败，请重试`);
      applySnapshot(snap);
      return;
    }
    if (taskStore.taskList.length === 0) await taskStore.fetchTasks();
    if (revision !== loadRevision) return;
    const done = taskStore.taskList.find(task =>
      task.state === 'succeeded' && (task.result?.output_files?.length ?? 0) > 0);
    if (done) applySnapshot(done);
    else taskHint.value = '请先完成剪辑，再选择成片处理音频';
  } catch (err) {
    if (revision === loadRevision) taskHint.value = (err as Error).message;
  } finally {
    if (revision === loadRevision) taskLoading.value = false;
  }
}

function pickActiveTask() {
  void loadTaskProducts(props.taskId || taskStore.activeTaskId || undefined);
}

function chooseSource(next: AudioSource) {
  source.value = next;
  if (next === 'task' && taskProducts.value.length === 0) pickActiveTask();
}

function fmtLufs(value: number | null | undefined): string {
  return typeof value === 'number' && Number.isFinite(value) ? value.toFixed(2) : '—';
}

/** 实际归一模式优先取 item，item 没给就看 applied。 */
function loudnormMode(item: AudioPostItem, applied?: AudioPostApplied): string {
  return (item.loudnorm_mode ?? item.normalization_type
    ?? (applied?.loudnorm_mode as string | undefined) ?? '') || '';
}

/** dynamic 的后果要说出来：动态模式会随节目起伏改增益，不等于坏，但要提示。 */
function loudnormDynamicNote(item: AudioPostItem, applied?: AudioPostApplied): string {
  return loudnormMode(item, applied) === 'dynamic'
    ? '本次未走线性增益（dynamic），响度可能有呼吸感'
    : '';
}

function duckTargetDb(item: AudioPostItem, applied?: AudioPostApplied): number {
  return item.duck_db ?? (applied?.duck_db as number | undefined) ?? 0;
}

function duckMeasuredDb(item: AudioPostItem): number | null {
  const value = item.duck_measured_db ?? null;
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function duckWasSkipped(item: AudioPostItem, applied?: AudioPostApplied): boolean {
  if (item.duck_skipped === true || applied?.duck_skipped === true) return true;
  return item.duck_applied === false;
}

function duckSkipReason(item: AudioPostItem, applied?: AudioPostApplied): string {
  return String(item.duck_skipped_reason ?? item.duck_skip_reason
    ?? (applied?.duck_skip_reason as string | undefined) ?? '');
}

function duckSkipText(item: AudioPostItem, applied?: AudioPostApplied): string {
  const reason = duckSkipReason(item, applied);
  if (reason) return reason.includes('未提供') || reason.includes('BGM')
    ? '未执行 BGM 压低（未提供 BGM）'
    : `未执行 BGM 压低（${reason}）`;
  return '未执行 BGM 压低（未提供 BGM）';
}

/** 只是「本次没勾选」时不该染红；缺 BGM 这种降级才要显眼。 */
function duckSkipTone(applied?: AudioPostApplied): 'warn' | 'muted' {
  return applied?.duck_bgm === true ? 'warn' : 'muted';
}

function narrationSegments(item: AudioPostItem): AudioSilenceSegment[] {
  return item.narration_silence_segments ?? [];
}

function mixedSegments(item: AudioPostItem): AudioSilenceSegment[] {
  return item.silence_segments ?? [];
}

function segLabel(segment: AudioSilenceSegment): string {
  return `${segment.start.toFixed(2)}–${segment.end.toFixed(2)}s`;
}

function toggleSegments(key: string) {
  openSegments.value = { ...openSegments.value, [key]: !openSegments.value[key] };
}

async function copyRange(segment: AudioSilenceSegment) {
  const text = `${segLabel(segment)}（${segment.duration.toFixed(2)}s）`;
  try {
    await navigator.clipboard?.writeText(text);
    appStore.addToast({ type: 'success', title: '已复制时段', message: text });
  } catch {
    appStore.addToast({ type: 'info', title: '时段', message: text });
  }
}

function buildPayload(): AudioPostRequest {
  const common: AudioPostRequest = {
    source: source.value,
    preset: preset.value,
    normalize: normalize.value,
    target_lufs: targetLufs.value,
    duck_bgm: duckBgm.value,
    duck_level: duckLevel.value,
    bgm_path: bgmPath.value.trim() || undefined,
    bgm_fill: bgmFill.value,
    narration_path: narrationPath.value.trim() || undefined,
    validate_voice: validateVoice.value,
  };
  if (source.value === 'task') {
    return { ...common, task_id: taskId.value.trim() };
  }
  return { ...common, input_paths: [...paths.value] };
}

async function runProcessing() {
  if (!canRun.value) return;
  running.value = true;
  emit('busy', true);
  error.value = null;
  result.value = null;
  try {
    const res = await apiClient.requestLegacy<AudioPostResponse>('/remix/audio/process', {
      method: 'POST',
      body: JSON.stringify(buildPayload()),
      // 批量 + 两遍 loudnorm + 压低实测：别用默认 30s 掐断
      timeoutMs: 1800000,
    });
    result.value = res;
    if (res.failed.length > 0) {
      appStore.addToast({
        type: res.done > 0 ? 'warning' : 'error',
        title: `${res.done}/${res.total} 个成片处理完成`,
        message: res.failed[0]?.message,
      });
    } else {
      appStore.addToast({
        type: 'success',
        title: '成片音频后处理完成',
        message: `${res.done} 个成片 · 输出到 ${res.output_dir}`,
      });
    }
  } catch (err) {
    error.value = (err as Error).message;
  } finally {
    running.value = false;
    emit('busy', false);
  }
}

async function loadPresets() {
  try {
    const res = await legacyApi.audioProfiles();
    catalog.value = res.presets ?? [];
    applyPreset(preset.value);
  } catch (err) {
    // 预设拿不到不影响手动调参，只是少了「引擎同档默认值」。
    console.warn('[音频] 预设读取失败:', (err as Error).message);
  }
}

onMounted(() => {
  applyPreset(preset.value);
  void loadPresets();
  pickActiveTask();
});

watch(() => [props.taskId, props.initialPreset] as const, () => {
  if (running.value) return;
  source.value = 'task';
  result.value = null;
  error.value = null;
  applyPreset(props.initialPreset || 'voice_clear');
  pickActiveTask();
});

// 任务切换时刷新产物回显（只读快照，不触发任何渲染）
watch(
  () => taskStore.activeTaskId,
  (id) => {
    if (id && !props.taskId && !running.value) void loadTaskProducts(id);
  }
);
</script>

<template>
    <section class="audio-panel" data-testid="audio-post-panel">
      <header class="audio-head">
        <div class="audio-title">
          <span class="audio-icon"><Volume2 :size="15" /></span>
          <h2>成片音频后处理</h2>
          <span class="audio-hint">混剪成片的后处理：响度归一 · BGM 压低 · 旁白静音提示</span>
        </div>
        <button type="button" class="run-btn" :disabled="!canRun" @click="runProcessing">
          <Loader2 v-if="running" :size="14" class="spin" />
          <Play v-else :size="14" />
          <span>{{ running ? '处理中…' : `开始处理${runCount ? `（${runCount}）` : ''}` }}</span>
        </button>
      </header>

      <fieldset class="audio-fields" :disabled="running">
      <div v-if="!props.taskId" class="source-row">
        <button
          type="button"
          class="source-btn"
          :class="{ active: source === 'task' }"
          @click="chooseSource('task')"
        >
          <FileVideo :size="13" />
          <span>用当前混剪成片</span>
        </button>
        <button
          type="button"
          class="source-btn"
          :class="{ active: source === 'file' }"
          @click="chooseSource('file')"
        >
          <FileAudio :size="13" />
          <span>处理手选文件</span>
        </button>
        <button type="button" class="ghost-btn" :disabled="taskLoading" @click="pickActiveTask">
          <RefreshCw :size="12" :class="{ spin: taskLoading }" />
          <span>刷新成片</span>
        </button>
      </div>

      <div v-if="source === 'task'" class="task-box">
        <div class="task-head">
          <span class="task-title">当前任务成片</span>
          <span class="task-hint" data-testid="audio-task-hint">{{ taskHint || '读取中…' }}</span>
        </div>
        <ul v-if="taskProducts.length" class="task-list">
          <li v-for="product in taskProducts" :key="product" class="task-item">
            <FileVideo :size="12" class="path-icon" />
            <span class="path-text" :title="product">{{ baseName(product) }}</span>
          </li>
        </ul>
        <p v-if="taskProducts.length" class="empty-hint">
          处理结果另存为新文件。
        </p>
        <button v-if="props.taskId" class="ghost-btn" :disabled="taskLoading" @click="pickActiveTask">重新读取成片</button>
        <p v-if="!taskProducts.length" class="empty-hint">
          请先完成剪辑，再选择成片处理音频。
        </p>
      </div>

      <div class="preset-row">
        <button
          v-for="item in presets"
          :key="item.id"
          type="button"
          class="preset-chip"
          :class="{ active: preset === item.id }"
          @click="applyPreset(item.id)"
        >
          <span class="preset-label">{{ item.label }}</span>
          <span class="preset-hint">{{ item.hint }}</span>
        </button>
      </div>

      <div class="control-grid">
        <div class="control">
          <label class="control-head">
            <input v-model="normalize" type="checkbox" />
            <span>响度统一（最终混音上两遍 loudnorm）</span>
          </label>
          <div class="control-body">
            <span class="field-label">目标响度</span>
            <input
              v-model.number="targetLufs"
              class="num-input"
              type="number"
              step="0.5"
              min="-40"
              max="-5"
              :disabled="!normalize"
            />
            <span class="unit">LUFS</span>
          </div>
          <span class="field-note">
            先混音（原声 + BGM）再归一：第一遍测量、第二遍带 measured_*。实际走 linear 还是
            dynamic 由 ffmpeg 决定，结果里如实显示。
          </span>
        </div>

        <div class="control">
          <label class="control-head">
            <input v-model="duckBgm" type="checkbox" />
            <span>旁白出现时压低 BGM（侧链）</span>
          </label>
          <div class="control-body">
            <span class="field-label">目标压低</span>
            <input
              v-model.number="duckLevel"
              class="num-input"
              type="number"
              step="1"
              min="-30"
              max="0"
              :disabled="!duckBgm"
            />
            <span class="unit">dB</span>
            <input
              v-model="bgmPath"
              class="text-input"
              :disabled="!duckBgm"
              placeholder="BGM 文件路径（留空则不压）"
              spellcheck="false"
            />
          </div>
          <div class="control-body">
            <span class="field-label">BGM 短于成片</span>
            <select v-model="bgmFill" class="select-input" :disabled="!duckBgm">
              <option value="loop">循环补满</option>
              <option value="pad">尾部补静音</option>
            </select>
          </div>
          <span class="field-note">
            这里的 dB 是<b>目标值</b>：实际压深由声源决定，结果里另给实测值。输入自带原声背景时，
            BGM 与原音轨是叠加关系（不做原轨分离）。
          </span>
        </div>

        <div class="control">
          <label class="control-head">
            <input v-model="validateVoice" type="checkbox" />
            <span>旁白静音区间提示</span>
          </label>
          <div class="control-body">
            <input
              v-model="narrationPath"
              class="text-input"
              placeholder="独立旁白轨路径（可选）"
              spellcheck="false"
            />
          </div>
          <span class="field-note">
            只在<b>独立旁白轨</b>上跑 silencedetect；没有旁白轨就退到混合轨，而 BGM 会掩盖旁白空白。
            没有预期文本/时序对齐时不会宣称「旁白完整」。
          </span>
        </div>
      </div>

      <div v-if="source === 'file'" class="picker">
        <div class="picker-head">
          <span class="picker-title">
            <Mic :size="13" />
            手选文件 {{ paths.length }}
          </span>
          <div class="picker-actions">
            <button type="button" class="ghost-btn" @click="addLibrary">
              <Plus :size="12" /><span>加入已选素材</span>
            </button>
            <button type="button" class="ghost-btn" @click="browseFiles">
              <FolderOpen :size="12" /><span>浏览文件</span>
            </button>
          </div>
        </div>

        <div class="path-row">
          <input
            v-model="manualPath"
            class="text-input path-input"
            placeholder="也可以直接粘贴文件路径"
            spellcheck="false"
            @keyup.enter="addManual"
          />
          <button type="button" class="ghost-btn" @click="addManual">
            <Download :size="12" /><span>添加</span>
          </button>
        </div>

        <ul v-if="paths.length" class="path-list">
          <li v-for="path in paths" :key="path" class="path-item">
            <FileAudio :size="12" class="path-icon" />
            <span class="path-text" :title="path">{{ baseName(path) }}</span>
            <button type="button" class="icon-btn" title="移除" @click="removePath(path)">
              <X :size="12" />
            </button>
          </li>
        </ul>
        <p v-else class="empty-hint">还没有待处理文件：从素材库选素材，或直接挑文件。</p>
      </div>

      </fieldset>

      <div v-if="error" class="audio-error">
        <AlertCircle :size="14" />
        <span>{{ error }}</span>
      </div>

      <div v-if="result" class="result-box">
        <div class="result-summary">
          <span class="result-ok"><Check :size="13" /> 完成 {{ result.done }} / {{ result.total }}</span>
          <span class="result-src">
            {{ result.source === 'task'
              ? `来源：混剪成片（${result.task_id || taskId || '任务'}）`
              : '来源：手选文件' }}
          </span>
          <span class="result-dir" :title="result.output_dir">{{ result.output_dir }}</span>
          <button class="ghost-btn" @click="openOutput(result.output_dir)">打开输出目录</button>
        </div>

        <ul class="result-list">
          <li v-for="item in result.processed" :key="item.output" class="result-item">
            <div class="result-line">
              <span class="result-name" :title="item.input">{{ baseName(item.input) }}</span>
              <span class="result-out" :title="item.output">→ {{ baseName(item.output) }}</span>
              <span class="result-dur">{{ item.duration.toFixed(2) }}s</span>
              <button class="ghost-btn" data-testid="audio-open-output" @click="openOutput(item.output)">播放成片</button>
            </div>

            <div class="result-line result-meta">
              <template v-if="item.loudness_after !== null">
                <span class="meta-label">响度</span>
                <span>目标 {{ fmtLufs(item.loudness_target) }} →
                  实测 {{ fmtLufs(item.loudness_after) }} LUFS</span>
                <span class="chip"
                      :class="loudnormMode(item, result.applied) === 'linear' ? 'chip-ok' : 'chip-warn'">
                  {{ loudnormMode(item, result.applied) || '模式未知' }}
                </span>
                <span v-if="item.loudness_ok === true" class="chip chip-ok">达标</span>
                <span v-else-if="item.loudness_ok === false" class="chip chip-warn">未达标</span>
                <span v-if="loudnormDynamicNote(item, result.applied)" class="meta-warn">
                  {{ loudnormDynamicNote(item, result.applied) }}
                </span>
              </template>
              <template v-else>
                <span class="meta-label">响度</span>
                <span class="meta-sub">未做响度统一</span>
              </template>
            </div>

            <div class="result-line result-meta">
              <span class="meta-label">压低</span>
              <template v-if="duckWasSkipped(item, result.applied)">
                <span class="chip"
                      :class="duckSkipTone(result.applied) === 'warn' ? 'chip-skip' : ''">
                  {{ duckSkipText(item, result.applied) }}
                </span>
              </template>
              <template v-else>
                <span>目标约 {{ Math.abs(duckTargetDb(item, result.applied)).toFixed(0) }} dB，
                  实测 {{ duckMeasuredDb(item) === null ? '未测到' : `${duckMeasuredDb(item)} dB` }}（随音频变化）</span>
                <span v-if="item.duck_gap_db !== null && item.duck_gap_db !== undefined" class="meta-sub">
                  停顿回弹 {{ item.duck_gap_db }} dB
                </span>
                <span v-if="item.duck_measure_skipped" class="meta-sub">
                  （实测跳过：{{ item.duck_measure_skipped }}）
                </span>
              </template>
            </div>

            <div class="result-line result-meta">
              <span class="meta-label">旁白静音区间提示</span>
              <span>{{ narrationSegments(item).length }} 段</span>
              <button
                v-if="narrationSegments(item).length"
                type="button"
                class="link-btn"
                @click="toggleSegments(item.output)"
              >
                {{ openSegments[item.output] ? '收起时段' : '展开时段' }}
              </button>
              <span class="meta-sub">{{ item.narration_note || '没有独立旁白轨时，这里只能落到混合轨，BGM 会掩盖旁白空白' }}</span>
              <span v-if="!item.voice_integrity_verified" class="chip chip-warn">未验证</span>
            </div>

            <ul v-if="openSegments[item.output]" class="seg-list">
              <li v-for="(seg, idx) in narrationSegments(item)" :key="`${item.output}-${idx}`"
                  class="seg-item" @click="copyRange(seg)">
                <span class="seg-range">{{ segLabel(seg) }}</span>
                <span class="seg-dur">{{ seg.duration.toFixed(2) }}s</span>
              </li>
            </ul>

            <div class="result-line result-meta">
              <span class="meta-label">混合轨静音</span>
              <span>{{ mixedSegments(item).length }} 段 / {{ item.silence_total }}s</span>
              <span class="meta-sub">含 BGM/原声，不代表旁白完整性</span>
            </div>
          </li>
        </ul>

        <ul v-if="result.failed.length" class="fail-list">
          <li v-for="fail in result.failed" :key="fail.input" class="fail-item">
            <AlertCircle :size="12" />
            <span class="fail-name">{{ baseName(fail.input) }}</span>
            <span v-if="fail.stage" class="fail-stage">[{{ fail.stage }}]</span>
            <span class="fail-msg">{{ fail.message }}</span>
          </li>
        </ul>
      </div>
    </section>
</template>

<style scoped>
.audio-fields { display: flex; flex-direction: column; gap: 12px; border: 0; padding: 0; margin: 0; min-width: 0; }
/* ---------------- 音频面板 ---------------- */
.audio-panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 14px;
  background: var(--surface-card);
  border: 1px solid var(--border);
  border-radius: var(--radius-card);
  box-shadow: var(--shadow-sm);
}

.audio-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.audio-title {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.audio-icon {
  display: grid;
  place-items: center;
  width: 28px;
  height: 28px;
  color: var(--primary-text);
  background: var(--primary-light);
  border-radius: var(--radius-sm);
}

.audio-title h2 {
  margin: 0;
  font-size: 14px;
  font-weight: 700;
  color: var(--text-hero);
}

.audio-hint {
  font-size: 11px;
  color: var(--text-muted);
}

.run-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 32px;
  padding: 0 14px;
  font-size: 12.5px;
  font-weight: 600;
  font-family: inherit;
  color: #ffffff;
  background: var(--primary);
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  cursor: pointer;
  white-space: nowrap;
}

.run-btn:hover:not(:disabled) {
  background: var(--primary-hover);
}

.run-btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.preset-row {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
}

.preset-chip {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 8px 10px;
  text-align: left;
  font-family: inherit;
  background: var(--surface-alt);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  cursor: pointer;
  transition: all 0.15s;
}

.preset-chip:hover {
  border-color: var(--primary-border);
}

.preset-chip.active {
  background: var(--primary-light);
  border-color: var(--primary);
}

.preset-label {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--text-title);
}

.preset-chip.active .preset-label {
  color: var(--primary-text);
}

.preset-hint {
  font-size: 10.5px;
  color: var(--text-muted);
}

.control-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
  gap: 10px;
}

.control {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px;
  background: var(--surface-alt);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-sm);
}

.control-head {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--text-title);
  cursor: pointer;
}

.control-head input[type='checkbox'] {
  accent-color: var(--primary);
  cursor: pointer;
}

.control-body {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.field-label {
  font-size: 11.5px;
  color: var(--text-sub);
  white-space: nowrap;
}

.field-note {
  font-size: 11px;
  color: var(--text-muted);
  line-height: 1.5;
}

.num-input {
  width: 72px;
  height: 28px;
  padding: 0 8px;
  font-size: 12px;
  font-family: inherit;
  color: var(--text-body);
  background: var(--surface-card);
  border: 1px solid var(--border);
  border-radius: 6px;
  outline: none;
}

.num-input:focus,
.text-input:focus {
  border-color: var(--border-focus);
  box-shadow: 0 0 0 3px var(--border-glow);
}

.unit {
  font-size: 11px;
  color: var(--text-muted);
}

.text-input {
  flex: 1;
  min-width: 140px;
  height: 28px;
  padding: 0 8px;
  font-size: 12px;
  font-family: inherit;
  color: var(--text-body);
  background: var(--surface-card);
  border: 1px solid var(--border);
  border-radius: 6px;
  outline: none;
}

.picker {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px;
  background: var(--surface-alt);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-sm);
}

.picker-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.picker-title {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--text-title);
}

.picker-actions {
  display: flex;
  gap: 6px;
}

.path-row {
  display: flex;
  gap: 6px;
}

.path-input {
  flex: 1;
}

.path-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
  max-height: 150px;
  overflow-y: auto;
}

.path-item {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 5px 8px;
  font-size: 12px;
  background: var(--surface-card);
  border: 1px solid var(--border-subtle);
  border-radius: 6px;
}

.path-icon {
  color: var(--text-muted);
  flex-shrink: 0;
}

.path-text {
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-body);
}

.empty-hint {
  margin: 0;
  font-size: 11.5px;
  color: var(--text-muted);
}

.ghost-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 28px;
  padding: 0 10px;
  font-size: 11.5px;
  font-family: inherit;
  color: var(--text-body);
  background: var(--surface-card);
  border: 1px solid var(--border);
  border-radius: 6px;
  cursor: pointer;
  white-space: nowrap;
  transition: all 0.15s;
}

.ghost-btn:hover:not(:disabled) {
  border-color: var(--primary-border);
  color: var(--primary-text);
}

.icon-btn {
  display: grid;
  place-items: center;
  width: 20px;
  height: 20px;
  color: var(--text-muted);
  background: transparent;
  border: none;
  border-radius: 4px;
  cursor: pointer;
}

.icon-btn:hover {
  color: var(--danger-text);
  background: var(--danger-light);
}

.audio-error {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 10px;
  font-size: 12px;
  color: var(--danger-text);
  background: var(--danger-light);
  border: 1px solid var(--danger-border);
  border-radius: var(--radius-sm);
}

.result-box {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px;
  background: var(--surface-alt);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-sm);
}

.result-summary {
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 12px;
}

.result-ok {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-weight: 600;
  color: var(--success-text);
}

.result-dir {
  color: var(--text-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.result-list,
.fail-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
  max-height: 180px;
  overflow-y: auto;
}

.result-item {
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: 4px;
  padding: 5px 8px;
  font-size: 11.5px;
  background: var(--surface-card);
  border: 1px solid var(--border-subtle);
  border-radius: 6px;
}

.result-name {
  font-weight: 600;
  color: var(--text-title);
  max-width: 180px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.result-meta {
  color: var(--text-sub);
}

.result-out {
  color: var(--text-muted);
  max-width: 160px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.fail-item {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 5px 8px;
  font-size: 11.5px;
  color: var(--danger-text);
  background: var(--danger-light);
  border: 1px solid var(--danger-border);
  border-radius: 6px;
}

.fail-name {
  font-weight: 600;
  white-space: nowrap;
}

.fail-msg {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* ---------------- 入口 / 任务成片 ---------------- */
.source-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.source-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 30px;
  padding: 0 12px;
  font-size: 12px;
  font-family: inherit;
  color: var(--text-body);
  background: var(--surface-card);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  cursor: pointer;
  transition: all 0.15s;
}

.source-btn:hover {
  border-color: var(--primary-border);
  color: var(--primary-text);
}

.source-btn.active {
  color: var(--primary-text);
  background: var(--primary-light);
  border-color: var(--primary);
}

.task-box {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 9px 10px;
  background: var(--surface-alt);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-sm);
}

.task-head {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 11.5px;
}

.task-title {
  font-weight: 600;
  color: var(--text-title);
}

.task-hint {
  color: var(--text-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.task-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
  max-height: 120px;
  overflow-y: auto;
}

.task-item {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 11.5px;
  color: var(--text-body);
}

.select-input {
  height: 28px;
  padding: 0 6px;
  font-size: 12px;
  font-family: inherit;
  color: var(--text-body);
  background: var(--surface-card);
  border: 1px solid var(--border);
  border-radius: 6px;
  outline: none;
}

/* ---------------- 结果条目 ---------------- */
.result-src {
  font-size: 11px;
  color: var(--text-muted);
}

.result-line {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.result-dur {
  font-size: 11px;
  color: var(--text-muted);
}

.meta-label {
  min-width: 56px;
  font-size: 11px;
  color: var(--text-muted);
}

.meta-sub {
  font-size: 11px;
  color: var(--text-muted);
}

.meta-warn {
  font-size: 11px;
  color: var(--warning-text, var(--text-sub));
}

.chip {
  padding: 1px 6px;
  font-size: 10.5px;
  border-radius: 4px;
  border: 1px solid var(--border);
  color: var(--text-sub);
  background: var(--surface-alt);
  white-space: nowrap;
}

.chip-ok {
  color: var(--success-text);
  background: var(--success-light, var(--surface-alt));
  border-color: var(--success-border, var(--border));
}

.chip-warn {
  color: var(--warning-text, var(--text-sub));
  background: var(--warning-light, var(--surface-alt));
  border-color: var(--warning-border, var(--border));
}

.chip-skip {
  color: var(--danger-text);
  background: var(--danger-light);
  border-color: var(--danger-border);
}

.link-btn {
  padding: 0;
  font-size: 11px;
  font-family: inherit;
  color: var(--primary-text);
  background: transparent;
  border: none;
  cursor: pointer;
  text-decoration: underline;
}

.seg-list {
  list-style: none;
  margin: 0;
  padding: 2px 0 0 56px;
  display: flex;
  flex-direction: column;
  gap: 2px;
  max-height: 120px;
  overflow-y: auto;
}

.seg-item {
  display: flex;
  gap: 10px;
  font-size: 11px;
  color: var(--text-sub);
  cursor: pointer;
}

.seg-item:hover {
  color: var(--primary-text);
}

.seg-range {
  font-variant-numeric: tabular-nums;
}

.seg-dur {
  color: var(--text-muted);
}

.fail-stage {
  font-size: 10.5px;
  color: var(--text-muted);
  white-space: nowrap;
}

.spin {
  animation: spin 0.9s linear infinite;
}

@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}
</style>
