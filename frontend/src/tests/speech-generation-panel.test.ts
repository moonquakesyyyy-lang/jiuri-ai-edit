// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils';
import { nextTick, reactive } from 'vue';
import SpeechGenerationPanel from '../components/agent/SpeechGenerationPanel.vue';
import { apiClient } from '../services/api-client';
import type { SpeechAudioAsset, SpeechGeneration, SpeechSegment } from '../types/speech';

let store: {
  sessionId: string;
  callTool: ReturnType<typeof vi.fn>;
  decide: ReturnType<typeof vi.fn>;
};
vi.mock('../stores/agent-session-store', () => ({ useAgentSessionStore: () => store }));

const wrappers: VueWrapper[] = [];
const segments: SpeechSegment[] = [
  { segment_id: 'seg-1', order: 0, text: '第一段口播。' },
  { segment_id: 'seg-2', order: 1, text: '第二段口播。' },
];

function generation(overrides: Partial<SpeechGeneration> = {}): SpeechGeneration {
  return {
    generation_id: 'G1',
    session_id: 'S1',
    speech_id: 'speech-1',
    draft_revision: 2,
    segment_ids: ['seg-1', 'seg-2'],
    segments: segments.map(item => ({
      ...item,
      text_digest: `digest-${item.segment_id}`,
    })),
    stage: 'audio',
    kind: 'tts',
    artifact_role: 'voice_track',
    profile: 'tts-profile',
    provider: 'openai',
    model: 'tts-model',
    voice: 'voice-a',
    provider_signature: 'tts-sig',
    estimate: { amount: null, currency: null, source: 'unavailable', status: 'unavailable' },
    status: 'draft',
    request_state: 'not_submitted',
    job_id: '',
    outputs: [],
    draft_digest: 'speech-draft-digest',
    client_request_id: 'TTS-ORIGINAL',
    ...overrides,
  };
}

function audioAsset(overrides: Partial<SpeechAudioAsset> = {}): SpeechAudioAsset {
  return {
    asset_id: 'speech_audio_1',
    generation_id: 'G1',
    session_id: 'S1',
    speech_id: 'speech-1',
    segment_id: 'seg-1',
    order: 0,
    asset_role: 'voice_track',
    media_kind: 'audio',
    mime_type: 'audio/mpeg',
    fingerprint: 'audio-sha',
    size_bytes: 4096,
    duration_seconds: 2,
    media_url: '/api/v1/agent/sessions/S1/speech-generations/G1/outputs/0/media',
    source_segment_text_digest: 'digest-seg-1',
    speech_revision: 2,
    adopted_speech_revision: 2,
    created_at: '',
    ...overrides,
  };
}

function mountPanel(overrides: Record<string, unknown> = {}) {
  const wrapper = mount(SpeechGenerationPanel, {
    props: {
      sessionId: 'S1',
      speechId: 'speech-1',
      draftRevision: 2,
      segments,
      dirty: false,
      ...overrides,
    },
  });
  wrappers.push(wrapper);
  return wrapper;
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(done => { resolve = done; });
  return { promise, resolve };
}

beforeEach(() => {
  store = reactive({ sessionId: 'S1', callTool: vi.fn(), decide: vi.fn() });
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('Unexpected request')));
});

afterEach(() => {
  wrappers.splice(0).forEach(wrapper => wrapper.unmount());
  expect(fetch).not.toHaveBeenCalled();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('口播配音面板', () => {
  it('指定段落准备不发送声线覆盖，并由独立费用确认生成 TTS 确认单', async () => {
    store.callTool.mockImplementation(async (tool: string) => {
      if (tool === 'prepare_speech_generation') {
        return { ok: true, result: { ready: true, requirements: [], generation_draft: generation({ segment_ids: ['seg-1'] }) } };
      }
      if (tool === 'confirm_speech_generation') {
        return {
          ok: true,
          result: {
            requires_confirmation: true,
            confirmation: {
              confirmation_id: 'C-speech',
              action: 'speech_tts_generation',
              type: 'tts_generation',
              payload: generation({ segment_ids: ['seg-1'] }),
              digest: 'speech-confirm-digest',
              state: 'pending',
            },
          },
        };
      }
      throw new Error(`Unexpected tool: ${tool}`);
    });
    const wrapper = mountPanel();
    await wrapper.get('[data-testid="speech-generation-scope"]').setValue('segments');
    const checks = wrapper.get('[data-testid="speech-generation-segments"]').findAll('input');
    await checks[1].setValue(false);
    await wrapper.get('[data-testid="speech-generation-prepare"]').trigger('click');
    await flushPromises();

    expect(store.callTool).toHaveBeenCalledWith('prepare_speech_generation', {
      base_revision: 2,
      scope: 'segments',
      segment_ids: ['seg-1'],
      client_request_id: expect.any(String),
    });
    const request = store.callTool.mock.calls[0][1];
    expect(request).not.toHaveProperty('voice');
    expect(request).not.toHaveProperty('rate');
    expect(request).not.toHaveProperty('pitch');
    expect(request).not.toHaveProperty('format');
    expect(wrapper.get('[data-testid="speech-generation-draft-G1"]').text()).toContain('tts-profile');
    await wrapper.get('[data-testid="speech-generation-fee-check-G1"]').setValue(true);
    await wrapper.get('[data-testid="speech-generation-confirm-G1"]').trigger('click');
    await flushPromises();
    expect(store.callTool).toHaveBeenLastCalledWith('confirm_speech_generation', {
      generation_id: 'G1',
      draft_digest: 'speech-draft-digest',
      cost_confirmed: true,
      client_request_id: expect.any(String),
    });
    expect(wrapper.get('[data-testid="speech-generation-confirmation-G1"]').text()).toContain('1 段：seg-1');
    expect(store.decide).not.toHaveBeenCalled();
  });

  it('unknown 只沿原 client request 显式恢复，不自动新建配音请求', async () => {
    store.callTool.mockResolvedValue({
      ok: true,
      result: { generation: generation({ status: 'queued', request_state: 'submitted', job_id: 'JOB1' }) },
    });
    const wrapper = mountPanel({
      generations: [generation({ status: 'unknown', request_state: 'unknown' })],
    });
    await wrapper.get('[data-testid="speech-generation-resume-G1"]').trigger('click');
    await flushPromises();
    expect(store.callTool).toHaveBeenCalledTimes(1);
    expect(store.callTool).toHaveBeenCalledWith('resume_speech_generation', {
      generation_id: 'G1',
      client_request_id: 'TTS-ORIGINAL',
    });
    expect(store.callTool.mock.calls.some(call => call[0] === 'confirm_speech_generation')).toBe(false);
  });

  it('音频 strict Blob 试听、采纳保持文稿 revision 并显示独立音轨资产', async () => {
    const output = {
      index: 0,
      segment_id: 'seg-1',
      order: 0,
      name: '第1段.mp3',
      media_kind: 'audio' as const,
      mime_type: 'audio/mpeg',
      duration_seconds: 2,
      available: true,
      media_url: '/api/v1/agent/sessions/S1/speech-generations/G1/outputs/0/media',
      asset_id: '',
      imported: false,
    };
    store.callTool.mockResolvedValue({
      ok: true,
      result: {
        session_id: 'S1',
        speech_draft: {
          speech_id: 'speech-1', session_id: 'S1', revision: 2, schema_version: 1,
          title: '口播', script: '第一段口播。第二段口播。', character_source: '',
          segments, created_at: '', updated_at: '',
        },
        speech_audio_assets: [audioAsset()],
        generation: generation({ status: 'adopted', request_state: 'submitted', outputs: [output] }),
        asset: audioAsset(),
        binding: {
          speech_id: 'speech-1', segment_id: 'seg-1', order: 0, asset_id: 'speech_audio_1',
          asset_role: 'voice_track', source_generation_id: 'G1', speech_revision: 2, adopted_speech_revision: 2,
        },
      },
    });
    const blob = vi.spyOn(apiClient, 'getAuthenticatedBlobUrl').mockResolvedValue('blob:voice');
    const revoke = vi.spyOn(apiClient, 'revokeBlobUrl');
    const wrapper = mountPanel({
      generations: [generation({ status: 'succeeded', request_state: 'submitted', job_id: 'JOB1', outputs: [output] })],
    });
    await wrapper.get('[data-testid="speech-generation-listen-G1-0"]').trigger('click');
    await flushPromises();
    expect(blob).toHaveBeenCalledWith(output.media_url, { strict: true });
    expect(wrapper.get('audio').attributes('src')).toBe('blob:voice');
    await wrapper.get('[data-testid="speech-generation-adopt-G1-0"]').trigger('click');
    await flushPromises();
    expect(store.callTool).toHaveBeenCalledWith('adopt_speech_generation', {
      generation_id: 'G1',
      output_index: 0,
      base_revision: 2,
      segment_id: 'seg-1',
      client_request_id: expect.any(String),
    });
    await wrapper.setProps({ audioAssets: [audioAsset()] });
    expect(wrapper.get('[data-testid="speech-generation-asset-G1-0"]').text()).toContain('speech_audio_1');
    store.sessionId = 'S2';
    await wrapper.setProps({ sessionId: 'S2', generations: [], audioAssets: [] });
    await flushPromises();
    expect(revoke).toHaveBeenCalledWith(output.media_url);
  });

  it('同一 generation 的两段音轨可连续采纳，已采纳段禁止重复', async () => {
    const outputs = [
      {
        index: 0, segment_id: 'seg-1', order: 0, name: '第1段.mp3', media_kind: 'audio' as const,
        mime_type: 'audio/mpeg', duration_seconds: 2, available: true,
        media_url: '/api/v1/agent/sessions/S1/speech-generations/G1/outputs/0/media',
        asset_id: '', imported: false,
      },
      {
        index: 1, segment_id: 'seg-2', order: 1, name: '第2段.wav', media_kind: 'audio' as const,
        mime_type: 'audio/wav', duration_seconds: 2, available: true,
        media_url: '/api/v1/agent/sessions/S1/speech-generations/G1/outputs/1/media',
        asset_id: '', imported: false,
      },
    ];
    const draft = {
      speech_id: 'speech-1', session_id: 'S1', revision: 2, schema_version: 1,
      title: '口播', script: '第一段口播。第二段口播。', character_source: '',
      segments, created_at: '', updated_at: '',
    };
    store.callTool
      .mockResolvedValueOnce({
        ok: true,
        result: {
          session_id: 'S1', speech_draft: draft, speech_audio_assets: [audioAsset()],
          generation: generation({
            status: 'adopted',
            request_state: 'submitted',
            outputs: [{ ...outputs[0], imported: true, asset_id: 'speech_audio_1' }, outputs[1]],
          }),
          asset: audioAsset(),
          binding: {
            speech_id: 'speech-1', segment_id: 'seg-1', order: 0, asset_id: 'speech_audio_1',
            asset_role: 'voice_track', source_generation_id: 'G1', speech_revision: 2, adopted_speech_revision: 2,
          },
        },
      })
      .mockResolvedValueOnce({
        ok: true,
        result: {
          session_id: 'S1', speech_draft: draft,
          speech_audio_assets: [audioAsset(), audioAsset({
            asset_id: 'speech_audio_2', segment_id: 'seg-2', order: 1,
          })],
          generation: generation({
            status: 'adopted',
            request_state: 'submitted',
            outputs: [
              { ...outputs[0], imported: true, asset_id: 'speech_audio_1' },
              { ...outputs[1], imported: true, asset_id: 'speech_audio_2' },
            ],
          }),
          asset: audioAsset({ asset_id: 'speech_audio_2', segment_id: 'seg-2', order: 1 }),
          binding: {
            speech_id: 'speech-1', segment_id: 'seg-2', order: 1, asset_id: 'speech_audio_2',
            asset_role: 'voice_track', source_generation_id: 'G1', speech_revision: 2, adopted_speech_revision: 2,
          },
        },
      });
    const wrapper = mountPanel({
      generations: [generation({ status: 'succeeded', request_state: 'submitted', job_id: 'JOB1', outputs })],
    });
    await wrapper.get('[data-testid="speech-generation-adopt-G1-0"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="speech-generation-adopt-G1-0"]').attributes('disabled')).toBeDefined();
    expect(wrapper.get('[data-testid="speech-generation-adopt-G1-1"]').attributes('disabled')).toBeUndefined();
    await wrapper.get('[data-testid="speech-generation-adopt-G1-1"]').trigger('click');
    await flushPromises();
    expect(store.callTool.mock.calls[1][1]).toMatchObject({ output_index: 1, segment_id: 'seg-2' });
    expect(wrapper.get('[data-testid="speech-generation-adopt-G1-1"]').attributes('disabled')).toBeDefined();
  });

  it('旧 generation revision 保留媒体历史，但当前稿只允许服务端核对后的新目标', () => {
    const old = generation({
      draft_revision: 1,
      status: 'adopted',
      request_state: 'submitted',
      outputs: [{
        index: 0, segment_id: 'seg-1', order: 0, name: '旧配音.mp3', media_kind: 'audio',
        mime_type: 'audio/mpeg', duration_seconds: 2, available: true,
        media_url: '/api/v1/agent/sessions/S1/speech-generations/G1/outputs/0/media',
        asset_id: '', imported: false,
      }],
    });
    const wrapper = mountPanel({ generations: [old] });
    expect(wrapper.find('[data-testid="speech-generation-draft-G1"]').exists()).toBe(true);
    expect(wrapper.get('[data-testid="speech-generation-adopt-G1-0"]').attributes('disabled')).toBeDefined();
    expect(wrapper.get('[data-testid="speech-generation-prepare"]').attributes('disabled')).toBeUndefined();
    expect(wrapper.get('[data-testid="speech-generation-draft-G1"]').text()).toContain('文稿 v1');
  });

  it('未保存文稿阻断准备和采纳且保留 generation 历史', () => {
    const succeeded = generation({
      status: 'succeeded',
      request_state: 'submitted',
      outputs: [{
        index: 0, segment_id: 'seg-1', order: 0, name: '配音.mp3', media_kind: 'audio',
        mime_type: 'audio/mpeg', duration_seconds: 2, available: true,
        media_url: '/api/v1/agent/sessions/S1/speech-generations/G1/outputs/0/media',
        asset_id: '', imported: false,
      }],
    });
    const wrapper = mountPanel({ dirty: true, generations: [succeeded] });
    expect(wrapper.get('[data-testid="speech-generation-dirty"]').text()).toContain('先保存');
    expect(wrapper.get('[data-testid="speech-generation-prepare"]').attributes('disabled')).toBeDefined();
    expect(wrapper.get('[data-testid="speech-generation-adopt-G1-0"]').attributes('disabled')).toBeDefined();
    expect(wrapper.find('[data-testid="speech-generation-draft-G1"]').exists()).toBe(true);
  });

  it('切换会话后晚到 Blob 被丢弃并释放', async () => {
    const late = deferred<string>();
    const url = '/api/v1/agent/sessions/S1/speech-generations/G1/outputs/0/media';
    vi.spyOn(apiClient, 'getAuthenticatedBlobUrl').mockReturnValue(late.promise);
    const revoke = vi.spyOn(apiClient, 'revokeBlobUrl');
    const wrapper = mountPanel({
      generations: [generation({
        status: 'succeeded',
        request_state: 'submitted',
        job_id: 'JOB1',
        outputs: [{
          index: 0, segment_id: 'seg-1', order: 0, name: '第1段.mp3', media_kind: 'audio', mime_type: 'audio/mpeg',
          duration_seconds: 2, available: true, media_url: url, asset_id: '', imported: false,
        }],
      })],
    });
    void wrapper.get('[data-testid="speech-generation-listen-G1-0"]').trigger('click');
    await nextTick();
    store.sessionId = 'S2';
    await wrapper.setProps({ sessionId: 'S2', generations: [] });
    late.resolve('blob:late');
    await flushPromises();
    expect(wrapper.find('audio').exists()).toBe(false);
    expect(revoke).toHaveBeenCalledWith(url);
  });
});
