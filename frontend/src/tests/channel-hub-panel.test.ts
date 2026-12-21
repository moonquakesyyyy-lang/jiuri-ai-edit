import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createPinia, setActivePinia } from 'pinia';
import { flushPromises, mount } from '@vue/test-utils';
import ChannelHubPanel from '../components/settings/ChannelHubPanel.vue';
import { channelHubApi } from '../services/channel-hub-api';
import type { ChannelHubState } from '../types/channel-hub';

function fixtureState(): ChannelHubState {
  return {
    channels: [
      {
        key: 'main-relay',
        name: '主力聚合渠道',
        base_url: 'https://api.example.com',
        api_key_set: true,
        api_key_masked: 'sk-a****9999',
        secret_key_set: false,
        secret_key_masked: '',
        headers: { 'User-Agent': 'JiuriTest/1' },
        rate_limit: { rps: 10, max_concurrency: 4, max_running: 2 },
        enabled: true,
        sort: 10,
        model_count: 1,
      },
    ],
    models: [
      {
        key: 'seed-audio-1.0',
        channel_key: 'main-relay',
        upstream_model: 'seed-audio-1.0',
        label: 'seed-audio-1.0',
        vendor: 'doubao',
        hint: '',
        tags: ['原生有声'],
        kind: 'audio',
        protocol: { plugin: 'doubao-audio', version: '1.1.0', settings: {} },
        capabilities: { prompt: { max_length: 2000 }, params: {} },
        pricing: { billing: 'per_call', currency: 'PTS', unit: 130, tiers: [] },
        enabled: true,
        sort: 10,
        status: 'online',
        enable_issues: [],
      },
    ],
    plugins: [
      {
        key: 'doubao-audio',
        name: '豆包（火山语音）· 音频',
        description: '火山引擎豆包语音音频生成',
        vendor: 'volcengine',
        kind: 'audio',
        mode: 'sync',
        method: 'POST',
        path: '/api/v3/tts/create',
        auth: { type: 'header', name: 'X-Api-Key' },
        channel_settings: {},
        latest_version: '1.1.0',
        builtin: true,
        enabled: true,
        model_count: 1,
        versions: [
          {
            version: '1.1.0',
            sha256: 'a'.repeat(64),
            builtin: true,
            kind: 'audio',
            mode: 'sync',
            auth: { type: 'header', name: 'X-Api-Key' },
            channel_settings: {},
            method: 'POST',
            path: '/api/v3/tts/create',
            description: '火山引擎豆包语音音频生成',
          },
        ],
      },
      {
        key: 'new-api-video',
        name: 'New API 视频',
        description: 'New API 网关 OpenAI 视频协议',
        vendor: 'new-api',
        kind: 'video',
        mode: 'async',
        method: 'POST',
        path: '/v1/videos',
        auth: { type: 'bearer' },
        channel_settings: {
          as: { type: 'enum', label: '素材传输格式', options: ['url', 'dataUrl', 'base64'], default: 'url' },
        },
        latest_version: '1.1.1',
        builtin: true,
        enabled: true,
        model_count: 0,
        versions: [
          {
            version: '1.1.1',
            sha256: 'b'.repeat(64),
            builtin: true,
            kind: 'video',
            mode: 'async',
            auth: { type: 'bearer' },
            channel_settings: {
              as: { type: 'enum', label: '素材传输格式', options: ['url', 'dataUrl', 'base64'], default: 'url' },
            },
            method: 'POST',
            path: '/v1/videos',
            description: 'New API 网关 OpenAI 视频协议',
          },
        ],
      },
    ],
    assignments: { tts: { channel_key: 'main-relay', model_key: 'seed-audio-1.0', voice: 'Cherry' } },
    uses: [{ id: 'tts', label: '配音' }, { id: 'video_t2v', label: '文生视频' }],
    runtime: { ready: true, node_version: 'v22.18.0', runtime: 'system:node' },
  };
}

beforeEach(() => {
  setActivePinia(createPinia());
  HTMLDialogElement.prototype.showModal = vi.fn(function (this: HTMLDialogElement) {
    this.setAttribute('open', '');
  });
  HTMLDialogElement.prototype.close = vi.fn(function (this: HTMLDialogElement) {
    this.removeAttribute('open');
  });
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('渠道与模型主从配置中心', () => {
  it('渲染左渠道右模型主从台与协议插件页签', async () => {
    vi.spyOn(channelHubApi, 'getState').mockResolvedValue(fixtureState());
    const wrapper = mount(ChannelHubPanel);
    await flushPromises();

    expect(wrapper.text()).toContain('主力聚合渠道');
    expect(wrapper.text()).toContain('seed-audio-1.0');
    expect(wrapper.text()).toContain('JS 沙箱就绪');

    await wrapper.get('[data-testid="hub-tab-plugins"]').trigger('click');
    expect(wrapper.text()).toContain('New API 视频');
    expect(wrapper.text()).toContain('POST /v1/videos');
    wrapper.unmount();
  });

  it('新增渠道弹窗支持一键添加 User-Agent 与限流并提交', async () => {
    const state = fixtureState();
    vi.spyOn(channelHubApi, 'getState').mockResolvedValue(state);
    const createSpy = vi.spyOn(channelHubApi, 'createChannel').mockResolvedValue(state);

    const wrapper = mount(ChannelHubPanel);
    await flushPromises();
    await wrapper.get('[data-testid="hub-add-channel"]').trigger('click');
    await wrapper.get('[data-testid="channel-name-input"]').setValue('火山官方渠道');
    await wrapper.get('[data-testid="channel-base-input"]').setValue('https://ark.cn-beijing.volces.com');
    await wrapper.get('[data-testid="channel-add-ua"]').trigger('click');
    await wrapper.get('[data-testid="channel-rps-input"]').setValue('8');
    await wrapper.get('[data-testid="channel-submit"]').trigger('submit');
    await flushPromises();

    expect(createSpy).toHaveBeenCalledTimes(1);
    const sent = createSpy.mock.calls[0][0];
    expect(sent.name).toBe('火山官方渠道');
    expect(sent.headers?.['User-Agent']).toContain('JiuriAIEdit');
    expect(sent.rate_limit?.rps).toBe(8);
    wrapper.unmount();
  });

  it('编辑模型双栏弹窗切换视频能力自动匹配协议插件并支持沙箱预检', async () => {
    const state = fixtureState();
    vi.spyOn(channelHubApi, 'getState').mockResolvedValue(state);
    const testSpy = vi.spyOn(channelHubApi, 'testModelDraft').mockResolvedValue({
      ok: true,
      dry_run: true,
      note: '沙箱钩子预检与请求构造通过',
      trace: [{ step: 'build_request', method: 'POST', url: 'https://api.example.com/v1/videos' }],
      latency_ms: 14,
    });

    const wrapper = mount(ChannelHubPanel);
    await flushPromises();
    await wrapper.get('[data-testid="hub-add-model"]').trigger('click');
    await wrapper.get('[data-testid="model-upstream-input"]').setValue('sd2.5-c1');
    await wrapper.get('[data-testid="model-kind-video"]').trigger('click');
    await flushPromises();

    expect(wrapper.find('[data-testid="protocol-option-new-api-video"]').exists()).toBe(true);
    await wrapper.get('[data-testid="model-test-dry"]').trigger('click');
    await flushPromises();

    expect(testSpy).toHaveBeenCalledTimes(1);
    expect(wrapper.get('[data-testid="model-probe-result"]').text()).toContain('测试通过');
    wrapper.unmount();
  });
});
