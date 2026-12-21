// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils';
import { reactive } from 'vue';
import SpeechCompositionPanel from '../components/agent/SpeechCompositionPanel.vue';
import { apiClient } from '../services/api-client';
import { desktopBridge } from '../services/desktop-bridge';
import type { AgentManifestAsset } from '../services/agent-session-api';
import type { ExecutionResult } from '../stores/agent-session-store';
import type {
  SpeechAudioAsset,
  SpeechGeneration,
  SpeechRenderRecord,
  SpeechRenderSummary,
  SpeechSegment,
} from '../types/speech';

let store: {
  sessionId: string;
  callTool: ReturnType<typeof vi.fn>;
};
vi.mock('../stores/agent-session-store', () => ({ useAgentSessionStore: () => store }));

const wrappers: VueWrapper[] = [];
const segments: SpeechSegment[] = [
  { segment_id: 'seg-1', order: 0, text: '第一段口播。' },
  { segment_id: 'seg-2', order: 1, text: '第二段口播。' },
];
const videos: AgentManifestAsset[] = [
  { asset_id: 'video-long', name: '六秒视频.mp4', path: 'D:/materials/six.mp4', duration: 6 },
  { asset_id: 'video-short', name: '一秒视频.mp4', path: 'D:/materials/one.mp4', duration: 1 },
];

function generation(overrides: Partial<SpeechGeneration> = {}): SpeechGeneration {
  return {
    generation_id: 'G1', session_id: 'S1', speech_id: 'speech-1', draft_revision: 1,
    segment_ids: ['seg-1', 'seg-2'],
    segments: segments.map(item => ({
      segment_id: item.segment_id,
      order: item.order,
      text_digest: `digest-${item.segment_id}`,
    })),
    stage: 'audio', kind: 'tts', artifact_role: 'voice_track',
    profile: 'tts-profile', provider: 'openai', model: 'tts', voice: 'voice',
    provider_signature: 'signature', estimate: null, status: 'adopted',
    request_state: 'submitted', job_id: 'JOB1', outputs: [],
    draft_digest: 'draft-digest', client_request_id: 'TTS-1',
    ...overrides,
  };
}

function audioAsset(overrides: Partial<SpeechAudioAsset> = {}): SpeechAudioAsset {
  const segment = segments.find(item => item.segment_id === (overrides.segment_id || 'seg-1'))!;
  return {
    asset_id: segment.segment_id === 'seg-1' ? 'audio-1' : 'audio-2',
    generation_id: 'G1', session_id: 'S1', speech_id: 'speech-1',
    segment_id: segment.segment_id, order: segment.order, asset_role: 'voice_track',
    media_kind: 'audio', mime_type: 'audio/mpeg', fingerprint: 'fingerprint',
    size_bytes: 100, duration_seconds: 2,
    media_url: `/api/v1/audio/${segment.segment_id}`,
    source_segment_text_digest: `digest-${segment.segment_id}`,
    speech_revision: 1, adopted_speech_revision: 1, created_at: '2026-11-12T00:00:00Z',
    ...overrides,
  };
}

function summary(overrides: Partial<SpeechRenderSummary> = {}): SpeechRenderSummary {
  return {
    cues: [
      {
        segment_id: 'seg-1', order: 0, text: '第一段口播。', asset_id: 'audio-1',
        start: 0, end: 2, duration_seconds: 2, sample_count: 96000,
      },
      {
        segment_id: 'seg-2', order: 1, text: '第二段口播。', asset_id: 'audio-2',
        start: 2, end: 4, duration_seconds: 2, sample_count: 96000,
      },
    ],
    total_audio_duration: 4,
    video_duration: 6,
    video_asset_id: 'video-long',
    video_name: '六秒视频.mp4',
    voice_mode: 'replace',
    voice_description: '原视频音轨替换为分段配音；配音结束后保留静音画面',
    subtitle_description: '输出粗分段 SRT 字幕',
    burn_subtitles: false,
    segment_count: 2,
    estimated_cost: { amount: 0, currency: 'CNY', source: 'local' },
    ...overrides,
  };
}

function renderRecord(overrides: Partial<SpeechRenderRecord> = {}): SpeechRenderRecord {
  return {
    client_request_id: 'speech-render-1',
    confirmation_id: 'C-render-1',
    state: 'approved',
    task_id: 'TASK-RENDER',
    base_revision: 1,
    video_asset_id: 'video-long',
    audio_asset_ids: ['audio-1', 'audio-2'],
    burn_subtitles: false,
    summary: summary(),
    ...overrides,
  };
}

function result(state: ExecutionResult['state'] = 'succeeded'): ExecutionResult {
  return {
    seq: 8,
    task_id: 'TASK-RENDER',
    kind: 'speech_render',
    state,
    files: [
      { index: 0, path: 'D:/outputs/speech-render.mp4', name: 'speech-render.mp4', exists: true, size_bytes: 500 },
      { index: 1, path: 'D:/outputs/speech-render.srt', name: 'speech-render.srt', exists: true, size_bytes: 100 },
    ],
    output_dir: 'D:/outputs',
    text: state === 'succeeded' ? '口播成片完成' : '口播成片失败',
    error: state === 'succeeded' ? null : { code: 'E_RENDER', message: '本地制作失败' },
  };
}

function mountPanel(overrides: Record<string, unknown> = {}) {
  const wrapper = mount(SpeechCompositionPanel, {
    props: {
      sessionId: 'S1',
      speechId: 'speech-1',
      draftRevision: 1,
      segments,
      dirty: false,
      videos,
      audioAssets: [audioAsset(), audioAsset({ segment_id: 'seg-2', order: 1 })],
      generations: [generation()],
      ...overrides,
    },
  });
  wrappers.push(wrapper);
  return wrapper;
}

beforeEach(() => {
  store = reactive({ sessionId: 'S1', callTool: vi.fn() });
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('Unexpected request')));
});

afterEach(() => {
  wrappers.splice(0).forEach(wrapper => wrapper.unmount());
  expect(fetch).not.toHaveBeenCalled();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('口播配音成片面板', () => {
  it('视频选择与 AssetStore 对齐，覆盖全部 12 种视频扩展名', () => {
    const supported = ['mp4', 'mov', 'mkv', 'webm', 'm4v', 'avi', 'flv', 'ts', 'mts', 'm2ts', 'wmv', '3gp'];
    const extensionVideos = supported.map((extension, index): AgentManifestAsset => ({
      asset_id: `video-${extension}`,
      name: `视频.${extension.toUpperCase()}`,
      path: `D:/materials/video-${index}.${extension}`,
      duration: 6,
    }));
    const wrapper = mountPanel({ videos: extensionVideos });
    const options = wrapper.get('[data-testid="speech-render-video"]').findAll('option')
      .map(option => option.attributes('value'));
    for (const extension of supported) expect(options).toContain(`video-${extension}`);
  });

  it('按当前文稿默认选中每段音轨，prepare 显示真实时长和字幕时序并生成确认单', async () => {
    store.callTool.mockResolvedValue({
      ok: true,
      result: {
        requires_confirmation: true,
        summary: summary(),
        confirmation: {
          confirmation_id: 'C-render-1',
          action: 'speech_render',
          args: {
            type: 'speech_render',
            base_revision: 1,
            video_asset_id: 'video-long',
            audio_asset_ids: ['audio-1', 'audio-2'],
            burn_subtitles: true,
            client_request_id: 'request-from-server',
            summary: summary({ burn_subtitles: true }),
          },
          digest: 'render-digest',
          state: 'pending',
        },
      },
    });
    const wrapper = mountPanel();
    await wrapper.get('[data-testid="speech-render-burn-subtitles"]').setValue(true);
    await wrapper.get('[data-testid="speech-render-prepare"]').trigger('click');
    await flushPromises();

    expect(store.callTool).toHaveBeenCalledWith('prepare_speech_render', {
      base_revision: 1,
      video_asset_id: 'video-long',
      audio_asset_ids: ['audio-1', 'audio-2'],
      burn_subtitles: true,
      client_request_id: expect.any(String),
    });
    const requestId = store.callTool.mock.calls[0][1].client_request_id;
    expect(wrapper.emitted('confirmation-created')?.[0]).toEqual([requestId]);
    expect(wrapper.get('[data-testid="speech-render-summary"]').text()).toContain('配音总时长 4.00 秒');
    expect(wrapper.get('[data-testid="speech-render-summary"]').text()).toContain('视频时长 6.00 秒');
    expect(wrapper.findAll('[data-testid="speech-render-cue"]')).toHaveLength(2);
    expect(wrapper.get('[data-testid="speech-render-cues"]').text()).toContain('00:02.00 → 00:04.00');
  });

  it('缺段阻断准备，视频短于音轨时显示拒绝原因', async () => {
    const wrapper = mountPanel({ audioAssets: [audioAsset()] });
    expect(wrapper.get('[data-testid="speech-render-missing-audio"]').text()).toContain('第 2 段');
    expect(wrapper.get('[data-testid="speech-render-prepare"]').attributes('disabled')).toBeDefined();

    await wrapper.setProps({
      audioAssets: [audioAsset(), audioAsset({ segment_id: 'seg-2', order: 1 })],
    });
    await wrapper.get('[data-testid="speech-render-video"]').setValue('video-short');
    store.callTool.mockRejectedValueOnce(new Error('视频时长 1.00 秒短于配音总时长 4.00 秒，请选择更长视频。'));
    await wrapper.get('[data-testid="speech-render-prepare"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="speech-render-error"]').text()).toContain('请选择更长视频');
    expect(wrapper.find('[data-testid="speech-render-summary"]').exists()).toBe(false);
  });

  it('提交结果未知后原参数重试沿用同一 client_request_id', async () => {
    store.callTool.mockRejectedValueOnce(new Error('提交结果未知，请恢复原请求。'));
    const wrapper = mountPanel();
    await wrapper.get('[data-testid="speech-render-prepare"]').trigger('click');
    await flushPromises();
    const first = store.callTool.mock.calls[0][1].client_request_id;
    store.callTool.mockResolvedValueOnce({
      ok: true,
      result: {
        requires_confirmation: true,
        summary: summary(),
        confirmation: {
          confirmation_id: 'C-render-1', action: 'speech_render', digest: 'digest',
          args: { type: 'speech_render', summary: summary() }, state: 'pending',
        },
      },
    });
    await wrapper.get('[data-testid="speech-render-prepare"]').trigger('click');
    await flushPromises();
    expect(store.callTool.mock.calls[1][1].client_request_id).toBe(first);
  });

  it('刷新后从 speech_renders 恢复摘要并由 observe 查询同一制作请求', async () => {
    store.callTool.mockResolvedValue({
      ok: true,
      result: {
        speech_render: renderRecord({ state: 'unknown', task_id: 'TASK-RENDER' }),
      },
    });
    const wrapper = mountPanel({ renders: [renderRecord({ state: 'unknown' })] });
    expect(wrapper.get('[data-testid="speech-render-summary"]').text()).toContain('六秒视频.mp4');
    expect(wrapper.get('[data-testid="speech-render-job-speech-render-1"]').text()).toContain('提交结果待核对');
    await wrapper.get('[data-testid="speech-render-observe-speech-render-1"]').trigger('click');
    await flushPromises();
    expect(store.callTool).toHaveBeenCalledWith('observe_speech_render', {
      client_request_id: 'speech-render-1',
    });
    expect(store.callTool.mock.calls.some(call => call[0] === 'prepare_speech_render')).toBe(false);
  });

  it('仅对本地中断结果提供原配置重试，同 source 复用固定 client', async () => {
    const interrupted = result('failed');
    interrupted.error = { code: 'E_INTERRUPTED', message: '服务重启导致任务中断' };
    const confirmation = {
      confirmation_id: 'C-retry',
      action: 'speech_render',
      digest: 'retry-digest',
      state: 'pending',
      args: {
        type: 'speech_render',
        client_request_id: 'speech-retry_deterministic',
        source_task_id: 'TASK-RENDER',
        summary: summary({ source_task_id: 'TASK-RENDER' }),
      },
    };
    store.callTool.mockResolvedValue({
      ok: true,
      result: {
        requires_confirmation: true,
        confirmation,
        summary: summary({ source_task_id: 'TASK-RENDER' }),
        source_task_id: 'TASK-RENDER',
      },
    });
    const wrapper = mountPanel({ results: [interrupted] });
    const retry = wrapper.get('[data-testid="speech-render-retry"]');
    expect(retry.text()).toContain('按原配置重试');
    await retry.trigger('click');
    await flushPromises();
    const first = store.callTool.mock.calls[0];
    expect(first[0]).toBe('retry_speech_render');
    expect(first[1]).toMatchObject({
      source_task_id: 'TASK-RENDER',
      client_request_id: expect.any(String),
    });
    expect(wrapper.emitted('confirmation-created')?.[0]).toEqual(['speech-retry_deterministic']);
    await retry.trigger('click');
    await flushPromises();
    expect(store.callTool.mock.calls[1][1].client_request_id)
      .toBe(first[1].client_request_id);
  });

  it('非 E_INTERRUPTED 的普通失败不显示原配置重试', () => {
    const wrapper = mountPanel({ results: [result('failed')] });
    expect(wrapper.find('[data-testid="speech-render-retry"]').exists()).toBe(false);
  });

  it('复用通用 execution_result 播放成片，并下载、打开 SRT', async () => {
    vi.spyOn(apiClient, 'getOutputMediaUrl').mockImplementation(async (_taskId, index) =>
      `/api/v1/tasks/TASK-RENDER/outputs/${index}/media`);
    vi.spyOn(apiClient, 'getAuthenticatedBlobUrl').mockResolvedValue('blob:subtitle');
    vi.spyOn(apiClient, 'revokeBlobUrl');
    const openPath = vi.spyOn(desktopBridge, 'openPath').mockResolvedValue();
    let downloadedName = '';
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
      downloadedName = this.download;
    });
    const wrapper = mountPanel({ results: [result()] });

    await wrapper.get('[data-testid="speech-render-result-video"]').trigger('click');
    await flushPromises();
    expect(apiClient.getOutputMediaUrl).toHaveBeenCalledWith('TASK-RENDER', 0);
    expect(wrapper.get('[data-testid="speech-render-player"]').attributes('src'))
      .toBe('/api/v1/tasks/TASK-RENDER/outputs/0/media');

    await wrapper.get('[data-testid="speech-render-srt-download"]').trigger('click');
    await flushPromises();
    expect(apiClient.getOutputMediaUrl).toHaveBeenCalledWith('TASK-RENDER', 1);
    expect(apiClient.getAuthenticatedBlobUrl).toHaveBeenCalledWith(
      '/api/v1/tasks/TASK-RENDER/outputs/1/media',
      { strict: true },
    );
    expect(downloadedName).toBe('speech-render.srt');

    await wrapper.get('[data-testid="speech-render-srt-open"]').trigger('click');
    await flushPromises();
    expect(openPath).toHaveBeenCalledWith('D:/outputs/speech-render.srt');
  });
});
