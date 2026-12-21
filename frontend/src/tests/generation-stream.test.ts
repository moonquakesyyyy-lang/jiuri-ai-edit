// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import GenerationStreamView from '../views/GenerationStreamView.vue';
import { channelHubApi } from '../services/channel-hub-api';
import { generationStreamApi } from '../services/generation-stream-api';
import { taskGateway } from '../services/task-gateway';
import { useGenerationComposerStore } from '../stores/generation-composer-store';
import type { ChannelHubState } from '../types/channel-hub';
import type { GenerationConversation, GenerationRecord } from '../types/generation-stream';

const mockHubState: ChannelHubState = {
  channels: [
    {
      key: 'gw-1',
      name: '默认中转站',
      base_url: 'https://gw.example.com',
      api_key_set: true,
      api_key_masked: 'sk-****1234',
      secret_key_set: false,
      secret_key_masked: '',
      headers: {},
      rate_limit: { rps: null, max_concurrency: null, max_running: null },
      enabled: true,
      sort: 10,
      model_count: 2,
    },
  ],
  models: [
    {
      key: 'img-gpt',
      channel_key: 'gw-1',
      upstream_model: 'gpt-image-1',
      label: 'GPT 图像 1',
      vendor: 'openai',
      hint: '高质感',
      tags: [],
      kind: 'image',
      protocol: { plugin: 'openai-image', version: '1.3.0', settings: { pathPrefix: '/v1' } },
      capabilities: {
        ops: ['t2i', 'i2i'],
        refs: { image: { on: true, max: 4, max_mb: 10 } },
        params: {
          ratio: { type: 'enum', label: '比例', open: true, options: ['1:1', '16:9'], default: '1:1' },
          count: { type: 'enum', label: '数量', open: true, options: [1, 2, 4], default: 1, unit: '张' },
        },
      },
      pricing: { billing: 'per_call', currency: 'CNY', unit: 0.3, tiers: [] },
      enabled: true,
      sort: 10,
      status: 'online',
      enable_issues: [],
    },
    {
      key: 'vid-sora',
      channel_key: 'gw-1',
      upstream_model: 'sora-2',
      label: 'Sora 2 视频',
      vendor: 'sora',
      hint: '',
      tags: [],
      kind: 'video',
      protocol: { plugin: 'new-api-video', version: '1.1.1', settings: { as: 'dataUrl' } },
      capabilities: {
        ops: ['t2v', 'i2v'],
        refs: { image: { on: true, max: 2, max_mb: 10 } },
        params: {
          ratio: { type: 'enum', label: '比例', open: true, options: ['16:9', '9:16'], default: '16:9' },
          duration: { type: 'number', label: '时长', open: true, min: 4, max: 12, step: 1, default: 5, unit: '秒' },
        },
      },
      pricing: { billing: 'per_second', currency: 'CNY', per_second: 0.5, tiers: [] },
      enabled: true,
      sort: 20,
      status: 'online',
      enable_issues: [],
    },
  ],
  plugins: [],
  assignments: {},
  uses: [],
  runtime: { ready: true, node_version: 'v24.0.0', runtime: 'mock' },
};

const sampleConversation: GenerationConversation = {
  conversation_id: 'gconv_001',
  title: '赛博朋克咖啡馆海报',
  record_count: 1,
  active_jobs: 0,
  last_record_at: '2026-11-26T20:00:00+08:00',
  created_at: '2026-11-26T20:00:00+08:00',
  updated_at: '2026-11-26T20:00:00+08:00',
};

const sampleRecord: GenerationRecord = {
  record_id: 'grec_001',
  conversation_id: 'gconv_001',
  kind: 'image',
  channel_key: 'gw-1',
  model_key: 'img-gpt',
  model_label: 'GPT 图像 1',
  vendor: 'openai',
  prompt: '赛博朋克咖啡馆海报，雨夜霓虹反射',
  input: {
    prompt: '赛博朋克咖啡馆海报，雨夜霓虹反射',
    aspect_ratio: '16:9',
    _ui_params: { ratio: '16:9', count: 2 },
  },
  references: [],
  count: 2,
  estimated_cost: 0.6,
  currency: 'CNY',
  created_at: '2026-11-26T20:00:00+08:00',
  jobs: [
    {
      job_id: 'gjob_ok',
      record_id: 'grec_001',
      slot_index: 0,
      channel_key: 'gw-1',
      model_key: 'img-gpt',
      plugin_key: 'openai-image',
      plugin_version: '1.3.0',
      kind: 'image',
      status: 'succeeded',
      progress: 100,
      provider_task_id: '',
      outputs: [
        {
          kind: 'image',
          media_id: 'gm_out_1',
          mime: 'image/png',
          file_name: 'poster_1.png',
          size_bytes: 12000,
          url: '/api/v1/generation-stream/media/gm_out_1?exp=999&sig=abc',
          download_url: '/api/v1/generation-stream/media/gm_out_1?exp=999&sig=abc&download=1',
        },
      ],
      error_class: '',
      error_message: '',
      started_at: '2026-11-26T20:00:00+08:00',
      updated_at: '2026-11-26T20:00:03+08:00',
      finished_at: '2026-11-26T20:00:03+08:00',
    },
    {
      job_id: 'gjob_err',
      record_id: 'grec_001',
      slot_index: 1,
      channel_key: 'gw-1',
      model_key: 'img-gpt',
      plugin_key: 'openai-image',
      plugin_version: '1.3.0',
      kind: 'image',
      status: 'submit_unknown',
      progress: 5,
      provider_task_id: '',
      outputs: [],
      error_class: 'submit_unknown',
      error_message: '上游提交响应超时，为避免重复扣费已停止自动重发',
      started_at: '2026-11-26T20:00:00+08:00',
      updated_at: '2026-11-26T20:00:30+08:00',
      finished_at: '2026-11-26T20:00:30+08:00',
    },
  ],
};

const wrappers: VueWrapper[] = [];

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, resolve, reject };
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  setActivePinia(createPinia());
  vi.spyOn(channelHubApi, 'getState').mockResolvedValue(mockHubState);
  vi.spyOn(generationStreamApi, 'listConversations').mockResolvedValue({ conversations: [] });
  vi.spyOn(generationStreamApi, 'listRecords').mockResolvedValue({
    conversation: sampleConversation,
    records: [sampleRecord],
  });
  vi.spyOn(generationStreamApi, 'createRecord').mockResolvedValue({
    conversation: sampleConversation,
    record: sampleRecord,
    idempotent_replay: false,
  });
  vi.spyOn(generationStreamApi, 'listCanvasTargets').mockResolvedValue({ targets: [] });
  vi.spyOn(generationStreamApi, 'sendToCanvas').mockResolvedValue({
    session_id: 'sess_new_001',
    canvas_id: 'canvas-abc',
    revision: 1,
    node_ids: ['gen-node-1'],
  });
});

afterEach(() => {
  wrappers.splice(0).forEach((w) => w.unmount());
  vi.restoreAllMocks();
  localStorage.clear();
  sessionStorage.clear();
});

describe('对话式直接生成流（Phase 2）', () => {
  it('A 的旧加载晚于 B 返回时丢弃旧响应，并将提交目标保持为 B', async () => {
    const conversationA = { ...sampleConversation, conversation_id: 'conv-A', title: '对话 A' };
    const conversationB = { ...sampleConversation, conversation_id: 'conv-B', title: '对话 B' };
    const recordsA = deferred<{ conversation: GenerationConversation; records: GenerationRecord[] }>();
    const recordsB = deferred<{ conversation: GenerationConversation; records: GenerationRecord[] }>();
    vi.mocked(generationStreamApi.listConversations).mockResolvedValue({
      conversations: [conversationA, conversationB],
    });
    vi.mocked(generationStreamApi.listRecords).mockImplementation((conversationId) => {
      if (conversationId === 'conv-A') return recordsA.promise;
      if (conversationId === 'conv-B') return recordsB.promise;
      return Promise.resolve({ conversation: sampleConversation, records: [sampleRecord] });
    });

    const wrapper = mount(GenerationStreamView);
    wrappers.push(wrapper);
    await flushPromises();

    await wrapper.get('[data-testid="gs-conv-conv-A"] .gs-conv-btn').trigger('click');
    await wrapper.get('[data-testid="gs-conv-conv-B"] .gs-conv-btn').trigger('click');
    recordsB.resolve({ conversation: conversationB, records: [] });
    await flushPromises();
    recordsA.resolve({
      conversation: conversationA,
      records: [{ ...sampleRecord, record_id: 'record-A', conversation_id: 'conv-A' }],
    });
    await flushPromises();

    expect(wrapper.get('[data-testid="gs-active-title"]').text()).toBe('对话 B');
    expect(wrapper.text()).not.toContain('record-A');
    await wrapper.get('[data-testid="uc-prompt-input"]').setValue('提交到当前对话');
    await wrapper.get('[data-testid="uc-submit-btn"]').trigger('click');
    await flushPromises();
    expect(generationStreamApi.createRecord).toHaveBeenCalledWith(
      'conv-B',
      expect.objectContaining({ prompt: '提交到当前对话' }),
      expect.any(String),
    );
  });

  it('未决的同一草稿重试复用幂等键，明确成功后新意图轮换键', async () => {
    const input = {
      conversationId: 'conv-A',
      model_key: 'img-gpt',
      prompt: '相同草稿',
      params: {},
      references: { images: [], videos: [], audios: [] },
      count: 1,
    };
    vi.mocked(generationStreamApi.createRecord)
      .mockRejectedValueOnce(new Error('网络连接中断'))
      .mockResolvedValue({ conversation: sampleConversation, record: sampleRecord, idempotent_replay: false });

    await expect(taskGateway.submitDirectGeneration(input)).rejects.toThrow('网络连接中断');
    await taskGateway.submitDirectGeneration(input);
    const firstKey = vi.mocked(generationStreamApi.createRecord).mock.calls.at(-2)?.[2];
    const retryKey = vi.mocked(generationStreamApi.createRecord).mock.calls.at(-1)?.[2];
    expect(retryKey).toBe(firstKey);

    await taskGateway.submitDirectGeneration(input);
    const nextIntentKey = vi.mocked(generationStreamApi.createRecord).mock.calls.at(-1)?.[2];
    expect(nextIntentKey).not.toBe(retryKey);
  });

  it('空状态展示居中清透输入卡，支持切换模式、估算单次成本并提交生成', async () => {
    const wrapper = mount(GenerationStreamView);
    wrappers.push(wrapper);
    await flushPromises();

    expect(wrapper.get('[data-testid="uc-model-trigger"]').text()).toContain('GPT 图像 1');
    expect(wrapper.get('[data-testid="uc-cost-estimate"]').text()).toContain('¥0.3');

    // 切到视频模式，验证模型切换与按秒计费估算（5秒 × ¥0.5 = ¥2.5）
    await wrapper.get('[data-testid="uc-mode-video"]').trigger('click');
    expect(wrapper.get('[data-testid="uc-model-trigger"]').text()).toContain('Sora 2 视频');
    expect(wrapper.get('[data-testid="uc-cost-estimate"]').text()).toContain('¥2.5');

    // 切回图片并修改数量为 2，验证成本翻倍为 ¥0.6
    await wrapper.get('[data-testid="uc-mode-image"]').trigger('click');
    await wrapper.get('[data-testid="uc-param-count-2"]').trigger('click');
    expect(wrapper.get('[data-testid="uc-cost-estimate"]').text()).toContain('¥0.6');

    // 输入提示词并点击生成
    await wrapper.get('[data-testid="uc-prompt-input"]').setValue('赛博朋克咖啡馆海报');
    await wrapper.get('[data-testid="uc-submit-btn"]').trigger('click');
    await flushPromises();

    expect(generationStreamApi.createRecord).toHaveBeenCalledTimes(1);
    expect(wrapper.get('[data-testid="gs-active-title"]').text()).toContain('赛博朋克咖啡馆海报');
    expect(wrapper.find('[data-testid="gen-slot-gjob_ok"]').exists()).toBe(true);
    expect(wrapper.get('[data-testid="gen-slot-gjob_err"]').text()).toContain('状态未知（防重扣费）');
  });

  it('支持用作参考、重新编辑、再次生成与发到画布四连闭环', async () => {
    vi.mocked(generationStreamApi.listConversations).mockResolvedValue({
      conversations: [sampleConversation],
    });
    const wrapper = mount(GenerationStreamView);
    wrappers.push(wrapper);
    await flushPromises();

    // 打开已有对话
    await wrapper.get('[data-testid="gs-conv-gconv_001"] .gs-conv-btn').trigger('click');
    await flushPromises();

    const composer = useGenerationComposerStore();

    // 1) 用作参考：把第一格产物塞回输入卡参考槽
    await wrapper.get('[data-testid="slot-use-ref"]').trigger('click');
    expect(composer.references).toHaveLength(1);
    expect(composer.references[0].media_id).toBe('gm_out_1');
    expect(wrapper.get('[data-testid="uc-references-row"]').text()).toContain('poster_1.png');

    // 2) 重新编辑：完整复原提示词与参数快照
    await wrapper.get('[data-testid="record-re-edit"]').trigger('click');
    expect(composer.prompt).toBe('赛博朋克咖啡馆海报，雨夜霓虹反射');
    expect(composer.currentParams.ratio).toBe('16:9');
    expect(composer.currentCount).toBe(2);

    // 3) 再次生成：按原记录快照再次提交
    await wrapper.get('[data-testid="record-regenerate"]').trigger('click');
    await flushPromises();
    expect(generationStreamApi.createRecord).toHaveBeenCalledWith(
      'gconv_001',
      expect.objectContaining({
        model_key: 'img-gpt',
        prompt: '赛博朋克咖啡馆海报，雨夜霓虹反射',
        count: 2,
      }),
      expect.any(String),
    );

    // 4) 发到画布：弹窗确认后调用后端接口
    await wrapper.get('[data-testid="slot-send-canvas"]').trigger('click');
    await flushPromises();
    await wrapper.get('[data-testid="stc-confirm-btn"]').trigger('click');
    await flushPromises();
    expect(generationStreamApi.sendToCanvas).toHaveBeenCalledWith(
      expect.objectContaining({
        target_mode: 'new',
        items: [expect.objectContaining({ media_id: 'gm_out_1', kind: 'image' })],
      }),
    );
  });
});
