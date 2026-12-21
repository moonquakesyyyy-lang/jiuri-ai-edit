<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { apiClient } from '@/services/api-client';
import { agentSessionApi } from '@/services/agent-session-api';

const props = withDefaults(defineProps<{ result?: Record<string, unknown>; assetIds: string[]; active?: boolean }>(), { active: true });
const emit = defineEmits<{ 'preview-position': [assetId: string, seconds: number] }>();
const showFrames = ref(false);
const frameErrors = ref<Record<string, boolean>>({});
const frameUrls = ref<Record<string, string>>({});
let controller: AbortController | null = null;
const asset = computed(() => {
  const candidate = props.result?.asset as Record<string, unknown> | undefined;
  return candidate && typeof candidate.asset_id === 'string' && props.assetIds.includes(candidate.asset_id) ? candidate : null;
});
const assetId = computed(() => String(asset.value?.asset_id || ''));
const duration = computed(() => typeof asset.value?.duration === 'number' ? asset.value.duration : 0);
const shots = computed(() => Array.isArray(props.result?.shots) ? props.result.shots.flatMap(value => {
  const shot = value as Record<string, unknown>;
  return shot && typeof shot.start === 'number' && typeof shot.end === 'number'
    && shot.start >= 0 && shot.end > shot.start && shot.end <= duration.value ? [{ start: shot.start, end: shot.end }] : [];
}).slice(0, 12) : []);
const frames = computed(() => Array.isArray(props.result?.frames) ? props.result.frames.flatMap(value => {
  const frame = value as Record<string, unknown>;
  if (!frame || typeof frame.preview_url !== 'string' || typeof frame.seconds !== 'number'
    || frame.asset_id !== assetId.value || frame.seconds < 0 || frame.seconds >= duration.value) return [];
  try {
    const base = new URL(apiClient.getBootstrap().apiBaseUrl);
    const target = new URL(frame.preview_url, base);
    const prefix = `/api/v1/assets/${encodeURIComponent(assetId.value)}/frames/`;
    if (target.origin !== base.origin || target.username || target.password || !target.pathname.startsWith(prefix)
      || !/^[a-f0-9]{24}$/.test(target.pathname.slice(prefix.length))) return [];
    return [{ seconds: frame.seconds, url: target.href }];
  } catch { return []; }
}).slice(0, 12) : []);
const errors = computed(() => Array.isArray(props.result?.frame_errors) ? props.result.frame_errors.length : 0);
const seconds = (value: number) => `${Number(value.toFixed(3))} 秒`;

function clearFrames() {
  controller?.abort(); controller = null;
  Object.values(frameUrls.value).forEach(url => URL.revokeObjectURL(url));
  frameUrls.value = {}; frameErrors.value = {};
}

async function loadFrames() {
  clearFrames();
  if (!showFrames.value || !props.active) return;
  const request = new AbortController(); controller = request;
  for (const frame of frames.value) {
    if (request.signal.aborted) return;
    const timer = setTimeout(() => request.abort(), 15000);
    try {
      const target = new URL(frame.url);
      const response = await fetch(target.origin + target.pathname, { headers: agentSessionApi.authHeaders(), signal: request.signal });
      if (!response.ok || !response.headers.get('content-type')?.startsWith('image/')) throw new Error('帧不可读取');
      const image = await response.blob();
      if (request.signal.aborted) return;
      frameUrls.value = { ...frameUrls.value, [frame.url]: URL.createObjectURL(image) };
    } catch {
      if (controller === request) frameErrors.value = { ...frameErrors.value, [frame.url]: true };
    } finally { clearTimeout(timer); }
  }
}
watch([showFrames, () => props.active, assetId], () => { void loadFrames(); });
onBeforeUnmount(clearFrames);
</script>

<template>
  <section v-if="asset" class="video-inspection" data-testid="video-inspection-card">
    <strong>{{ asset.name || '当前视频' }}</strong>
    <p>{{ seconds(duration) }} · {{ asset.width }} × {{ asset.height }} · {{ shots.length }} 个镜头区间</p>
    <p class="note">本地切镜与抽帧结果；画面内容可在关键帧中核对。</p>
    <p v-if="result?.shots_truncated" class="note">共检测到 {{ result.total_shots }} 镜，本次展示前 {{ shots.length }} 镜。</p>
    <ol class="shot-times">
      <li v-for="(shot, index) in shots" :key="index"><button type="button" :data-testid="`video-inspection-shot-${index}`"
        @click="emit('preview-position', assetId, shot.start)">第 {{ index + 1 }} 镜 · {{ seconds(shot.start) }} — {{ seconds(shot.end) }}</button></li>
    </ol>
    <button v-if="frames.length" type="button" data-testid="video-inspection-frames" :aria-expanded="showFrames"
      @click="showFrames = !showFrames">{{ showFrames ? '收起关键帧' : `查看 ${frames.length} 张关键帧` }}</button>
    <div v-if="showFrames" class="frames">
      <button v-for="frame in frames" :key="frame.url" type="button" @click="emit('preview-position', assetId, frame.seconds)">
        <img v-if="frameUrls[frame.url] && !frameErrors[frame.url]" :src="frameUrls[frame.url]" :alt="`${asset.name} ${seconds(frame.seconds)}`" loading="lazy" decoding="async" @error="frameErrors[frame.url] = true" />
        <span v-else-if="frameErrors[frame.url]">关键帧已失效，请重新检查视频</span><span v-else>正在读取关键帧…</span><span>{{ seconds(frame.seconds) }}</span>
      </button>
    </div>
    <p v-if="errors" role="status" class="note">{{ errors }} 张关键帧未能读取，已保留成功结果。</p>
  </section>
  <p v-else class="note">视频已不在当前素材清单，请重新读取素材。</p>
</template>

<style scoped>
.video-inspection{padding:10px 0;font-size:12px;color:var(--text-body)}.video-inspection p{margin:6px 0}.note{font-size:11px;color:var(--text-sub)}
.video-inspection button{padding:6px 9px;border:1px solid var(--border);border-radius:var(--radius-sm);background:var(--surface);color:var(--text-body);font:inherit;cursor:pointer}.video-inspection button:focus-visible{outline:2px solid var(--brand)}
.shot-times{display:flex;flex-wrap:wrap;gap:6px;list-style:none;padding:0;margin:10px 0}.frames{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;margin-top:8px}.frames button{display:flex;flex-direction:column;gap:4px;min-width:0}.frames img{width:100%;height:100px;object-fit:contain}.frames span{font-size:11px}@media(max-width:650px){.frames{grid-template-columns:repeat(2,minmax(0,1fr))}}
</style>
