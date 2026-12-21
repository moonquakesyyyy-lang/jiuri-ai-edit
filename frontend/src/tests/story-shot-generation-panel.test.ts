// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils';
import { nextTick, reactive } from 'vue';
import StoryShotGenerationPanel from '../components/agent/StoryShotGenerationPanel.vue';
import { apiClient } from '../services/api-client';
import type {
  StoryDraftContent,
  StoryImageGeneration,
  StoryMediaAsset,
  StoryVideoGeneration,
} from '../types/story-draft';

let store: {
  sessionId: string;
  callTool: ReturnType<typeof vi.fn>;
  decide: ReturnType<typeof vi.fn>;
  snapshot?: { session: { session_id: string }; story_media_assets?: StoryMediaAsset[] };
};
vi.mock('../stores/agent-session-store', () => ({ useAgentSessionStore: () => store }));

const wrappers: VueWrapper[] = [];

function shot(): StoryDraftContent['shots'][number] {
  return {
    shot_id: 'SH1',
    episode_id: 'E1',
    order: 1,
    character_ids: ['C1'],
    scene_id: 'SC1',
    duration_seconds: 3,
    visual_prompt: '男孩推开图书馆的门',
    video_prompt: '镜头缓慢推近',
    dialogue: '',
    voiceover: '',
    continuity: '蓝色外套',
    source_asset_ids: ['A1'],
  };
}

function generation(overrides: Partial<StoryVideoGeneration> = {}): StoryVideoGeneration {
  return {
    generation_id: 'G1',
    session_id: 'S1',
    story_id: 'STORY1',
    story_revision: 4,
    shot_id: 'SH1',
    shot_digest: 'shot-digest',
    draft_digest: 'draft-digest',
    kind: 't2v',
    stage: 'video',
    artifact_role: 'shot_video',
    provider: 'provider-a',
    model: 'video-model',
    provider_signature: 'provider-sig',
    reference_assets: [],
    options: { duration: 3, aspect: '9:16', resolution: '720p' },
    estimate: { amount: null, currency: null, source: 'unavailable', status: 'unavailable' },
    fee_confirmation: { required: true, reason: 'provider_capability_has_no_price_or_enforceable_limit' },
    status: 'draft',
    request_state: 'not_submitted',
    job_id: '',
    client_request_id: 'REQ-ORIGINAL',
    outputs: [],
    ...overrides,
  };
}

function imageGeneration(overrides: Partial<StoryImageGeneration> = {}): StoryImageGeneration {
  return {
    generation_id: 'KEY1',
    session_id: 'S1',
    story_id: 'STORY1',
    story_revision: 4,
    shot_id: 'SH1',
    shot_digest: 'shot-digest',
    draft_digest: 'image-draft-digest',
    kind: 'image',
    stage: 'keyframe',
    artifact_role: 'keyframe',
    provider: 'provider-image',
    model: 'image-model',
    provider_signature: 'image-provider-sig',
    reference_assets: [],
    capability: {
      ready: true,
      protocol: 'openai',
      sizes: ['1024x1536', '1536x1024', '1024x1024'],
      idempotent_submission: true,
    },
    options: { size: '1024x1536', count: 1 },
    estimate: { amount: null, currency: null, source: 'unavailable', status: 'unavailable' },
    fee_confirmation: { required: true, message: '请到服务商核对实际费用' },
    status: 'draft',
    request_state: 'not_submitted',
    job_id: '',
    client_request_id: 'IMAGE-REQ',
    outputs: [],
    ...overrides,
  };
}

function imageMedia(overrides: Partial<StoryMediaAsset> = {}): StoryMediaAsset {
  return {
    asset_id: 'IMG1',
    session_id: 'S1',
    story_id: 'STORY1',
    shot_id: 'SH1',
    source_generation_id: 'KEY1',
    output_index: 0,
    media_kind: 'image',
    asset_role: 'keyframe',
    fingerprint: 'image-sha',
    mime_type: 'image/png',
    width: 1024,
    height: 1536,
    size_bytes: 4096,
    media_url: '/api/v1/agent/sessions/S1/story-media/IMG1/media',
    created_at: '',
    story_revision: 4,
    adopted_story_revision: 4,
    ...overrides,
  };
}

function mountPanel(overrides: Record<string, unknown> = {}) {
  const wrapper = mount(StoryShotGenerationPanel, {
    props: {
      sessionId: 'S1',
      storyId: 'STORY1',
      storyRevision: 4,
      shots: [shot()],
      dirty: false,
      ...overrides,
    },
  });
  wrappers.push(wrapper);
  return wrapper;
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((done, fail) => { resolve = done; reject = fail; });
  return { promise, resolve, reject };
}

beforeEach(() => {
  store = reactive({ sessionId: 'S1', callTool: vi.fn(), decide: vi.fn() });
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('Unexpected network request')));
});

afterEach(() => {
  wrappers.splice(0).forEach(wrapper => wrapper.unmount());
  delete (window as typeof window & { __JIURI_BOOTSTRAP__?: unknown }).__JIURI_BOOTSTRAP__;
  expect(fetch).not.toHaveBeenCalled();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('短剧镜头生成面板', () => {
  it('100次同镜头生成每页十条，切页保留原结果归属', async () => {
    const generations = Array.from({ length: 100 }, (_, index) => generation({ generation_id: `PAGE${index}`,
      status: 'succeeded', request_state: 'resolved', updated_at: new Date(index * 1000).toISOString() }));
    const wrapper = mountPanel({ generations });
    expect(wrapper.findAll('.generation-card')).toHaveLength(10);
    expect(wrapper.find('[data-testid="story-generation-draft-PAGE99"]').exists()).toBe(true);
    await wrapper.get('[data-testid="story-history-pages-SH1"]').findAll('button')[1].trigger('click');
    expect(wrapper.find('[data-testid="story-generation-draft-PAGE89"]').exists()).toBe(true);
    expect(wrapper.findAll('.generation-card')).toHaveLength(10);
  });

  it('当前版本按剪辑绑定恢复，历史已采纳记录仍可切回采纳', async () => {
    const done = generation({ status: 'adopted', output_asset_id: 'OLD', request_state: 'resolved',
      outputs: [{ index: 0, name: '旧结果.mp4', media_kind: 'video', available: true }] });
    const wrapper = mountPanel({ generations: [done], currentBindings: { SH1: { assetId: 'NEW', start: 0, end: 3 } } });
    expect(wrapper.get('[data-testid="story-generation-adopt-G1-0"]').attributes('disabled')).toBeUndefined();
    expect(wrapper.text()).toContain('历史已采纳');
    await wrapper.setProps({ currentBindings: { SH1: { assetId: 'OLD', start: 0, end: 3 } } });
    expect(wrapper.text()).toContain('当前采用版本');
    expect(wrapper.get('[data-testid="story-generation-adopt-G1-0"]').attributes('disabled')).toBeDefined();
  });

  it('重复查看播放中的缓存结果复用URL，卸载释放', async () => {
    const blob = vi.spyOn(apiClient, 'getAuthenticatedBlobUrl').mockResolvedValue('blob:repeat');
    const revoke = vi.spyOn(apiClient, 'revokeBlobUrl');
    const wrapper = mountPanel({ generations: [generation({ status: 'succeeded', request_state: 'resolved',
      outputs: [{ index: 0, name: '结果.mp4', media_kind: 'video', available: true, media_url: '/repeat' }] })] });
    await wrapper.get('[data-testid="story-generation-view-G1-0"]').trigger('click');
    await flushPromises();
    await wrapper.get('video').trigger('play');
    await wrapper.get('[data-testid="story-generation-view-G1-0"]').trigger('click');
    expect(blob).toHaveBeenCalledTimes(1);
    expect(revoke).not.toHaveBeenCalled();
    wrapper.unmount();
    expect(revoke).toHaveBeenCalledWith('/repeat');
  });
  it('准备 T2V 只生成服务端草稿，展示模型参数并明确到服务商核对费用', async () => {
    store.callTool.mockResolvedValue({
      ok: true,
      result: { ready: true, requirements: [], generation_draft: generation() },
    });
    const wrapper = mountPanel();
    await wrapper.get('[data-testid="story-generation-prepare-SH1"]').trigger('click');
    await flushPromises();

    expect(store.callTool).toHaveBeenCalledWith('prepare_story_shot_generation', {
      base_story_revision: 4,
      shot_id: 'SH1',
      kind: 't2v',
      reference_asset_ids: [],
      options: { duration: 3, aspect: '9:16', resolution: '720p' },
      client_request_id: expect.any(String),
    });
    expect(wrapper.get('[data-testid="story-generation-draft-G1"]').text()).toContain('provider-a · video-model');
    expect(wrapper.get('[data-testid="story-generation-draft-G1"]').text()).toContain('3 秒 · 9:16 · 720p');
    expect(wrapper.get('[data-testid="story-generation-fee-G1"]').text()).toBe('请到服务商页面核对实际费用');
    expect(wrapper.find('[data-testid="story-generation-limit-G1"]').exists()).toBe(false);
    expect(store.decide).not.toHaveBeenCalled();
  });

  it('准备关键帧图片并按独立费用确认生成图像确认单', async () => {
    store.callTool.mockImplementation(async (tool: string) => {
      if (tool === 'prepare_story_shot_generation') {
        return {
          ok: true,
          result: {
            ready: true,
            generation_draft: imageGeneration({ options: { size: '1536x1024', count: 1 } }),
          },
        };
      }
      if (tool === 'confirm_story_shot_generation') {
        return {
          ok: true,
          result: {
            requires_confirmation: true,
            confirmation: {
              confirmation_id: 'C-image',
              action: 'story_shot_generation',
              type: 'image_generation',
              payload: { generation_id: 'KEY1', kind: 'image', model: 'image-model', options: { size: '1536x1024', count: 1 } },
              digest: 'image-confirm-digest',
              state: 'pending',
            },
          },
        };
      }
      throw new Error(`Unexpected tool: ${tool}`);
    });
    const wrapper = mountPanel();
    await wrapper.get('[data-testid="story-generation-image-size-SH1"]').setValue('1536x1024');
    await wrapper.get('[data-testid="story-generation-prepare-image-SH1"]').trigger('click');
    await flushPromises();

    expect(store.callTool).toHaveBeenCalledWith('prepare_story_shot_generation', {
      base_story_revision: 4,
      shot_id: 'SH1',
      kind: 'image',
      reference_asset_ids: [],
      options: { size: '1536x1024', count: 1 },
      client_request_id: expect.any(String),
    });
    const card = wrapper.get('[data-testid="story-generation-draft-KEY1"]');
    expect(card.text()).toContain('关键帧图片');
    expect(card.text()).toContain('image-model');
    expect(card.text()).toContain('1536x1024 · 1 张');
    expect(wrapper.get('[data-testid="story-generation-fee-KEY1"]').text()).toContain('服务商页面核对实际费用');
    await wrapper.get('[data-testid="story-generation-fee-check-KEY1"]').setValue(true);
    await wrapper.get('[data-testid="story-generation-submit-KEY1"]').trigger('click');
    await flushPromises();

    expect(store.callTool).toHaveBeenCalledWith('confirm_story_shot_generation', {
      generation_id: 'KEY1',
      draft_digest: 'image-draft-digest',
      cost_confirmed: true,
      client_request_id: expect.any(String),
    });
    expect(wrapper.get('[data-testid="story-generation-confirmation-KEY1"]').text()).toContain('1536x1024');
    expect(store.decide).not.toHaveBeenCalled();
  });

  it('关键帧图片使用 img Blob 预览，采纳保持 story revision 并关联媒体', async () => {
    const mediaUrl = '/api/v1/agent/sessions/S1/story-generations/KEY1/outputs/0/media';
    const keyframe = imageGeneration({
      status: 'succeeded',
      request_state: 'resolved',
      job_id: 'IMAGE-JOB',
      outputs: [{
        index: 0,
        name: '关键帧.png',
        media_kind: 'image',
        mime_type: 'image/png',
        width: 1024,
        height: 1536,
        available: true,
        media_url: mediaUrl,
      }],
    });
    store.snapshot = { session: { session_id: 'S1' }, story_media_assets: [imageMedia()] };
    store.callTool.mockResolvedValue({
      ok: true,
      result: {
        session_id: 'S1',
        story_draft: { story_id: 'STORY1', session_id: 'S1', revision: 4, content: {}, created_at: '', updated_at: '' },
        story_media_assets: [imageMedia()],
        generation: imageGeneration({
          status: 'adopted',
          request_state: 'resolved',
          output_asset_id: 'IMG1',
          binding: {
            shot_id: 'SH1',
            asset_id: 'IMG1',
            asset_role: 'keyframe',
            source_generation_id: 'KEY1',
            story_revision: 4,
            adopted_story_revision: 4,
          },
        }),
        asset: { asset_id: 'IMG1', media_kind: 'image' },
        binding: {
          shot_id: 'SH1',
          asset_id: 'IMG1',
          asset_role: 'keyframe',
          source_generation_id: 'KEY1',
          story_revision: 4,
          adopted_story_revision: 4,
        },
      },
    });
    vi.spyOn(apiClient, 'getAuthenticatedBlobUrl').mockResolvedValue('blob:keyframe');
    const revoke = vi.spyOn(apiClient, 'revokeBlobUrl');
    const wrapper = mountPanel({ generations: [keyframe] });
    await wrapper.get('[data-testid="story-generation-view-KEY1-0"]').trigger('click');
    await flushPromises();

    expect(wrapper.find('img[src="blob:keyframe"]').exists()).toBe(true);
    expect(wrapper.find('video').exists()).toBe(false);
    await wrapper.get('[data-testid="story-generation-adopt-KEY1-0"]').trigger('click');
    await flushPromises();
    expect(store.callTool).toHaveBeenCalledWith('adopt_story_generation', expect.objectContaining({
      generation_id: 'KEY1',
      base_story_revision: 4,
      shot_id: 'SH1',
    }));
    expect(wrapper.get('[data-testid="story-generation-media-binding-KEY1"]').text()).toContain('IMG1');

    store.sessionId = 'S2';
    await wrapper.setProps({ sessionId: 'S2', generations: [] });
    await flushPromises();
    expect(revoke).toHaveBeenCalledWith(mediaUrl);
  });

  it('I2V 仅提交同镜头已采纳关键帧并保留两条媒体历史', async () => {
    const keyframe = imageGeneration({
      status: 'adopted',
      request_state: 'resolved',
      output_asset_id: 'IMG1',
      binding: {
        shot_id: 'SH1',
        asset_id: 'IMG1',
        asset_role: 'keyframe',
        source_generation_id: 'KEY1',
        story_revision: 4,
        adopted_story_revision: 4,
      },
    });
    store.snapshot = { session: { session_id: 'S1' }, story_media_assets: [imageMedia()] };
    store.callTool.mockResolvedValue({
      ok: true,
      result: {
        ready: true,
        generation_draft: generation({
          generation_id: 'I2V1',
          kind: 'i2v',
          reference_assets: [{
            asset_id: 'IMG1',
            asset_role: 'keyframe',
            source_generation_id: 'KEY1',
            fingerprint: 'image-sha',
            width: 1024,
            height: 1536,
          }],
        }),
      },
    });
    const wrapper = mountPanel({ generations: [keyframe] });
    expect(wrapper.get('[data-testid="story-generation-keyframe-ref-SH1"]').text()).toContain('IMG1');
    expect(wrapper.get('[data-testid="story-generation-keyframe-ref-SH1"]').text()).toContain('1024×1536');
    await wrapper.get('[data-testid="story-generation-prepare-i2v-SH1"]').trigger('click');
    await flushPromises();

    expect(store.callTool).toHaveBeenCalledWith('prepare_story_shot_generation', expect.objectContaining({
      base_story_revision: 4,
      shot_id: 'SH1',
      kind: 'i2v',
      reference_asset_ids: ['IMG1'],
      options: { duration: 3, aspect: '9:16', resolution: '720p' },
    }));
    expect(wrapper.find('[data-testid="story-generation-draft-KEY1"]').exists()).toBe(true);
    expect(wrapper.find('[data-testid="story-generation-draft-I2V1"]').exists()).toBe(true);
    expect(wrapper.get('[data-testid="story-generation-reference-I2V1"]').text()).toContain('IMG1');
    expect(wrapper.get('[data-testid="story-generation-fee-check-I2V1"]').element).toHaveProperty('checked', false);
  });

  it('旧 revision 图片采纳交 current CAS，未采纳关键帧不启用 I2V', () => {
    const stale = imageGeneration({
      story_revision: 3,
      status: 'succeeded',
      request_state: 'resolved',
      job_id: 'IMAGE-JOB',
      outputs: [{
        index: 0,
        name: '旧关键帧.png',
        media_kind: 'image',
        mime_type: 'image/png',
        width: 1024,
        height: 1536,
        available: true,
      }],
    });
    const wrapper = mountPanel({ generations: [stale] });
    expect(wrapper.get('[data-testid="story-generation-adopt-KEY1-0"]').attributes('disabled')).toBeUndefined();
    expect(wrapper.get('[data-testid="story-generation-prepare-i2v-SH1"]').attributes('disabled')).toBeDefined();
    expect(wrapper.get('[data-testid="story-generation-draft-KEY1"]').text()).toContain('关键帧来自草稿 v3');
    expect(store.callTool).not.toHaveBeenCalled();
  });

  it('其他镜头视频采纳提升 revision 后，已采纳旧 revision 关键帧仍可生成 I2V', async () => {
    const secondShot = { ...shot(), shot_id: 'SH2', order: 2 };
    const adoptedKeyframe = imageGeneration({
      story_revision: 3,
      status: 'adopted',
      request_state: 'resolved',
      output_asset_id: 'IMG1',
      binding: {
        shot_id: 'SH1',
        asset_id: 'IMG1',
        asset_role: 'keyframe',
        source_generation_id: 'KEY1',
        story_revision: 3,
        adopted_story_revision: 3,
      },
    });
    const imageAwaitingAdoption = imageGeneration({
      generation_id: 'KEY2',
      story_revision: 3,
      status: 'succeeded',
      request_state: 'resolved',
      outputs: [{
        index: 0,
        name: '另一版关键帧.png',
        media_kind: 'image',
        mime_type: 'image/png',
        width: 1024,
        height: 1536,
        available: true,
      }],
    });
    const secondShotVideo = generation({
      generation_id: 'VID-SH2',
      story_revision: 4,
      shot_id: 'SH2',
      status: 'adopted',
      request_state: 'resolved',
    });
    store.snapshot = { session: { session_id: 'S1' }, story_media_assets: [imageMedia()] };
    store.callTool.mockResolvedValue({
      ok: true,
      result: {
        ready: true,
        generation_draft: generation({
          generation_id: 'I2V-SH1',
          kind: 'i2v',
          reference_assets: [{
            asset_id: 'IMG1',
            asset_role: 'keyframe',
            source_generation_id: 'KEY1',
            fingerprint: 'image-sha',
            width: 1024,
            height: 1536,
          }],
        }),
      },
    });
    const wrapper = mountPanel({
      storyRevision: 4,
      shots: [shot(), secondShot],
      generations: [adoptedKeyframe, imageAwaitingAdoption, secondShotVideo],
    });

    expect(wrapper.get('[data-testid="story-generation-prepare-i2v-SH1"]').attributes('disabled')).toBeUndefined();
    expect(wrapper.get('[data-testid="story-generation-adopt-KEY2-0"]').attributes('disabled')).toBeUndefined();
    await wrapper.get('[data-testid="story-generation-prepare-i2v-SH1"]').trigger('click');
    await flushPromises();
    expect(store.callTool).toHaveBeenCalledWith('prepare_story_shot_generation', expect.objectContaining({
      base_story_revision: 4,
      shot_id: 'SH1',
      kind: 'i2v',
      reference_asset_ids: ['IMG1'],
    }));
  });

  it('费用勾选后只创建确认单并定位 AgentChat 的唯一 approve 入口', async () => {
    store.callTool.mockImplementation(async (tool: string) => {
      if (tool === 'prepare_story_shot_generation') {
        return { ok: true, result: { ready: true, generation_draft: generation() } };
      }
      if (tool === 'confirm_story_shot_generation') {
        return {
          ok: true,
          result: {
            requires_confirmation: true,
            confirmation: {
              confirmation_id: 'C1',
              action: 'story_shot_generation',
              type: 'video_generation',
              payload: { generation_id: 'G1', story_revision: 4, shot_id: 'SH1', model: 'video-model', options: generation().options },
              digest: 'confirmation-digest',
              state: 'pending',
            },
          },
        };
      }
      throw new Error(`Unexpected tool: ${tool}`);
    });
    const wrapper = mountPanel();
    await wrapper.get('[data-testid="story-generation-prepare-SH1"]').trigger('click');
    await flushPromises();

    const submit = wrapper.get('[data-testid="story-generation-submit-G1"]');
    expect(submit.attributes('disabled')).toBeDefined();
    await wrapper.get('[data-testid="story-generation-fee-check-G1"]').setValue(true);
    expect(submit.attributes('disabled')).toBeUndefined();
    await submit.trigger('click');
    await flushPromises();

    expect(store.callTool).toHaveBeenCalledWith('confirm_story_shot_generation', {
      generation_id: 'G1',
      draft_digest: 'draft-digest',
      cost_confirmed: true,
      client_request_id: expect.any(String),
    });
    expect(store.decide).not.toHaveBeenCalled();
    expect(wrapper.get('[data-testid="story-generation-confirmation-G1"]').text()).toContain('费用确认单已创建');
    expect(wrapper.get('[data-testid="story-generation-confirmation-G1"]').text()).toContain('3 秒 · 9:16 · 720p');
    expect(wrapper.get('[data-testid="story-generation-confirmation-G1"]').text()).toContain('费用请以服务商页面为准');

    await wrapper.get('[data-testid="story-generation-focus-confirmation-G1"]').trigger('click');
    expect(wrapper.emitted('confirmation-created')).toEqual([['G1']]);
    expect(store.decide).not.toHaveBeenCalled();
    expect(store.callTool.mock.calls.map(call => call[0])).toEqual([
      'prepare_story_shot_generation',
      'confirm_story_shot_generation',
    ]);
  });

  it('查询服务端真实作业后受保护地址换 Blob 预览，并按输出采纳回填', async () => {
    store.callTool.mockImplementation(async (tool: string) => {
      if (tool === 'observe_story_generation') {
        return {
          ok: true,
          result: {
            generation: generation({
              status: 'succeeded',
              request_state: 'resolved',
              job_id: 'JOB1',
              outputs: [{
                index: 0,
                name: '镜头 1.mp4',
                media_kind: 'video',
                available: true,
                duration: 3,
                media_url: '/api/v1/agent/sessions/S1/story-generations/G1/outputs/0/media',
              }],
            }),
          },
        };
      }
      return {
        ok: true,
        result: {
          session_id: 'S1',
          story_draft: { story_id: 'STORY1', session_id: 'S1', revision: 5, content: {}, created_at: '', updated_at: '' },
          generation: generation({ status: 'adopted', request_state: 'resolved' }),
          binding: { shot_id: 'SH1', asset_id: 'A-G1', source_start_seconds: 0, source_end_seconds: 3, story_revision: 5 },
        },
      };
    });
    const blob = vi.spyOn(apiClient, 'getAuthenticatedBlobUrl').mockResolvedValue('blob:story-output');
    const wrapper = mountPanel({
      generations: [generation({ status: 'running', request_state: 'submitted', job_id: 'JOB1' })],
    });
    await wrapper.get('[data-testid="story-generation-observe-G1"]').trigger('click');
    await flushPromises();
    expect(store.callTool).toHaveBeenCalledWith('observe_story_generation', { generation_id: 'G1' });

    await wrapper.get('[data-testid="story-generation-view-G1-0"]').trigger('click');
    await flushPromises();
    expect(blob).toHaveBeenCalledWith(
      '/api/v1/agent/sessions/S1/story-generations/G1/outputs/0/media',
      { strict: true },
    );
    expect(wrapper.get('video').attributes('src')).toBe('blob:story-output');

    await wrapper.get('[data-testid="story-generation-adopt-G1-0"]').trigger('click');
    await flushPromises();
    expect(store.callTool).toHaveBeenCalledWith('adopt_story_generation', {
      generation_id: 'G1',
      output_index: 0,
      base_story_revision: 4,
      shot_id: 'SH1',
      client_request_id: expect.any(String),
    });
    expect(wrapper.get('[data-testid="story-generation-status"]').text()).toContain('A-G1');
  });

  it('多结果预览只保留最近四个 Blob 并释放最旧媒体', async () => {
    const generations = Array.from({ length: 5 }, (_, index) => generation({
      generation_id: `G${index + 1}`,
      shot_id: `SH${index + 1}`,
      status: 'succeeded',
      request_state: 'resolved',
      outputs: [{ index: 0, name: `镜头${index + 1}.mp4`, media_kind: 'video', available: true,
        media_url: `/api/v1/agent/sessions/S1/story-generations/G${index + 1}/outputs/0/media` }],
    }));
    vi.spyOn(apiClient, 'getAuthenticatedBlobUrl').mockImplementation(async (url) => `blob:${url}`);
    const revoke = vi.spyOn(apiClient, 'revokeBlobUrl');
    const wrapper = mountPanel({ generations });

    for (let index = 0; index < generations.length; index += 1) {
      await wrapper.get(`[data-testid="story-generation-view-G${index + 1}-0"]`).trigger('click');
      await flushPromises();
    }

    expect(revoke).toHaveBeenCalledWith(generations[0].outputs[0].media_url);
    expect(wrapper.findAll('video')).toHaveLength(4);
  });

  it('播放中的预览受淘汰保护，停止后可淘汰并释放', async () => {
    const generations = Array.from({ length: 6 }, (_, index) => generation({
      generation_id: `G${index + 1}`,
      shot_id: `SH${index + 1}`,
      status: 'succeeded',
      request_state: 'resolved',
      outputs: [{ index: 0, name: `镜头${index + 1}.mp4`, media_kind: 'video', available: true,
        media_url: `/api/v1/agent/sessions/S1/story-generations/G${index + 1}/outputs/0/media` }],
    }));
    vi.spyOn(apiClient, 'getAuthenticatedBlobUrl').mockImplementation(async url => `blob:${url}`);
    const revoke = vi.spyOn(apiClient, 'revokeBlobUrl');
    const wrapper = mountPanel({ generations });
    for (let index = 0; index < 4; index += 1) {
      await wrapper.get(`[data-testid="story-generation-view-G${index + 1}-0"]`).trigger('click');
      await flushPromises();
    }
    const playing = wrapper.get('[data-preview-key="G1:0"]');
    (playing.element as HTMLVideoElement).dispatchEvent(new Event('play'));
    await wrapper.get('[data-testid="story-generation-view-G5-0"]').trigger('click');
    await flushPromises();
    expect(wrapper.find('[data-preview-key="G1:0"]').exists()).toBe(true);
    expect(revoke).not.toHaveBeenCalledWith(generations[0].outputs[0].media_url);
    (playing.element as HTMLVideoElement).dispatchEvent(new Event('pause'));
    await wrapper.get('[data-testid="story-generation-view-G6-0"]').trigger('click');
    await flushPromises();
    expect(revoke).toHaveBeenCalledWith(generations[0].outputs[0].media_url);
  });

  it('严格认证媒体失败时显示播放器错误', async () => {
    (window as typeof window & { __JIURI_BOOTSTRAP__?: unknown }).__JIURI_BOOTSTRAP__ = {
      apiBaseUrl: 'http://127.0.0.1:9988',
      sessionToken: 'story-video-local-only',
      appVersion: '',
      desktop: false,
      frontendMode: 'dev',
    };
    vi.mocked(fetch).mockResolvedValue(new Response('', { status: 503 }));
    const wrapper = mountPanel({
      generations: [generation({
        status: 'succeeded',
        request_state: 'resolved',
        job_id: 'JOB1',
        outputs: [{
          index: 0,
          name: '镜头.mp4',
          media_kind: 'video',
          available: true,
          media_url: '/api/v1/agent/sessions/S1/story-generations/G1/outputs/0/media',
        }],
      })],
    });
    await wrapper.get('[data-testid="story-generation-view-G1-0"]').trigger('click');
    await flushPromises();

    expect(fetch).toHaveBeenCalledWith(
      'http://127.0.0.1:9988/api/v1/agent/sessions/S1/story-generations/G1/outputs/0/media',
      expect.objectContaining({ headers: expect.objectContaining({
        Authorization: 'Bearer story-video-local-only',
      }) }),
    );
    expect(wrapper.get('[data-testid="story-generation-error"]').text()).toBe('播放器加载失败，请稍后重试。');
    expect(wrapper.find('video').exists()).toBe(false);
    vi.mocked(fetch).mockClear();
  });

  it('切换会话后晚到 Blob 被丢弃并释放', async () => {
    const late = deferred<string>();
    const mediaUrl = '/api/v1/agent/sessions/S1/story-generations/G1/outputs/0/media';
    const blob = vi.spyOn(apiClient, 'getAuthenticatedBlobUrl').mockReturnValue(late.promise);
    const revoke = vi.spyOn(apiClient, 'revokeBlobUrl');
    const wrapper = mountPanel({
      generations: [generation({
        status: 'succeeded',
        request_state: 'resolved',
        job_id: 'JOB1',
        outputs: [{ index: 0, name: '镜头.mp4', media_kind: 'video', available: true, media_url: mediaUrl }],
      })],
    });
    void wrapper.get('[data-testid="story-generation-view-G1-0"]').trigger('click');
    await nextTick();
    store.sessionId = 'S2';
    await wrapper.setProps({ sessionId: 'S2', generations: [] });
    late.resolve('blob:late-preview');
    await flushPromises();

    expect(blob).toHaveBeenCalledWith(mediaUrl, { strict: true });
    expect(wrapper.find('video').exists()).toBe(false);
    expect(revoke).toHaveBeenCalledWith(mediaUrl);
  });

  it('未知提交只查询或显式恢复原记录，不自动重提付费请求', async () => {
    store.callTool.mockImplementation(async (tool: string) => {
      if (tool === 'observe_story_generation') throw Object.assign(new Error('提交结果待核对'), {
        code: 'E_STORY_GENERATION_SUBMISSION_UNKNOWN',
        status: 409,
      });
      return {
        ok: true,
        result: { generation: generation({ status: 'queued', request_state: 'resolved', job_id: 'JOB-RECOVERED' }) },
      };
    });
    const wrapper = mountPanel({
      generations: [generation({ status: 'unknown', request_state: 'unknown', client_request_id: 'REQ-ORIGINAL' })],
    });
    await wrapper.get('[data-testid="story-generation-observe-unknown-G1"]').trigger('click');
    await flushPromises();
    expect(store.callTool.mock.calls.map(call => call[0])).toEqual(['observe_story_generation']);

    await wrapper.get('[data-testid="story-generation-resume-G1"]').trigger('click');
    await flushPromises();
    expect(store.callTool).toHaveBeenLastCalledWith('resume_story_generation', {
      generation_id: 'G1',
      client_request_id: 'REQ-ORIGINAL',
    });
    expect(store.callTool.mock.calls.some(call => call[0] === 'confirm_story_shot_generation')).toBe(false);
    expect(store.decide).not.toHaveBeenCalled();
  });

  it('父稿有未保存修改时阻断准备和采纳', async () => {
    const done = generation({
      status: 'succeeded',
      request_state: 'resolved',
      job_id: 'JOB1',
      outputs: [{ index: 0, name: '镜头.mp4', media_kind: 'video', available: true, duration: 3 }],
    });
    const wrapper = mountPanel({ dirty: true, generations: [done] });
    expect(wrapper.get('[data-testid="story-generation-prepare-SH1"]').attributes('disabled')).toBeDefined();
    expect(wrapper.get('[data-testid="story-generation-adopt-G1-0"]').attributes('disabled')).toBeDefined();
    expect(wrapper.get('[data-testid="story-generation-dirty"]').text()).toContain('保存后');
    expect(store.callTool).not.toHaveBeenCalled();
  });

  it('其他会话或故事的快照记录不进入当前镜头归属', () => {
    const wrapper = mountPanel({
      generations: [
        generation({ session_id: 'S-other' }),
        generation({ generation_id: 'G2', story_id: 'STORY-other' }),
      ],
    });
    expect(wrapper.find('[data-testid="story-generation-draft-G1"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="story-generation-draft-G2"]').exists()).toBe(false);
    expect(wrapper.get('[data-testid="story-generation-prepare-SH1"]').text()).toContain('准备生成');
    expect(store.callTool).not.toHaveBeenCalled();
  });

  it('刷新恢复旧修订任务并保留原归属，同镜头可显式交服务端 CAS 采纳', async () => {
    store.callTool.mockResolvedValue({
      ok: true,
      result: {
        session_id: 'S1',
        story_draft: { story_id: 'STORY1', session_id: 'S1', revision: 6, content: {}, created_at: '', updated_at: '' },
        generation: generation({ story_revision: 4, status: 'adopted', request_state: 'resolved' }),
        binding: { shot_id: 'SH1', asset_id: 'A-OLD', source_start_seconds: 0, source_end_seconds: 3, story_revision: 6 },
      },
    });
    const wrapper = mountPanel({
      storyRevision: 5,
      generations: [generation({
        story_revision: 4,
        status: 'done',
        request_state: 'resolved',
        job_id: 'JOB-OLD',
        outputs: [{ index: 0, name: '旧版镜头.mp4', media_kind: 'video', available: true, duration: 3 }],
      })],
    });
    expect(wrapper.get('[data-testid="story-generation-shot-SH1"]').text()).toContain('生成自草稿 v4');
    expect(wrapper.get('[data-testid="story-generation-shot-SH1"]').text()).toContain('当前 v5');
    expect(wrapper.get('[data-testid="story-generation-adopt-G1-0"]').attributes('disabled')).toBeUndefined();
    await wrapper.get('[data-testid="story-generation-adopt-G1-0"]').trigger('click');
    await flushPromises();
    expect(store.callTool).toHaveBeenCalledWith('adopt_story_generation', expect.objectContaining({
      generation_id: 'G1',
      base_story_revision: 5,
      shot_id: 'SH1',
    }));
  });
});
