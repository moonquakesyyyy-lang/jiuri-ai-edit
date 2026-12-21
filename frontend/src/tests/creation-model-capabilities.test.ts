import { describe, expect, it } from 'vitest';
import { deriveCreationModelCapabilities } from '@/utils/creation-model-capabilities';
import type { ModelHub } from '@/types/api';

function hubFixture(overrides: Partial<ModelHub> = {}): ModelHub {
  return {
    providers: [
      {
        id: 'relay', name: '兼容中转', base_url: 'https://private.example/v1', protocol: 'openai',
        api_key_set: true, api_key_masked: 'sk-****', api_key: 'sk-secret',
        models: [
          { id: 'chat-model', kinds: ['chat'] },
          { id: 'vision-model', kinds: ['vision'], protocol: 'openai-vision' },
          { id: 'unlabelled-model', kinds: [] },
          { id: 'incompatible-model', kinds: ['video_t2v'] },
        ],
      },
      {
        id: 'native-tts', name: '免密语音', base_url: '', protocol: 'sapi', models: [],
      },
      {
        id: 'multi-key', name: '双密钥语音', base_url: 'https://voice.example', protocol: 'ali_nls',
        api_key_set: true, api_key2_set: false, models: [],
      },
      {
        id: 'unconfigured', name: '待配置中转', base_url: 'https://chat.example', protocol: 'openai',
        models: [{ id: 'ready-model', kinds: ['chat'] }],
      },
    ],
    assignments: {
      chat: { provider: 'relay', model: 'chat-model' },
      vision: { provider: 'relay', model: 'vision-model' },
      tts: { provider: 'native-tts', model: '' },
      video_t2v: { provider: 'relay', model: 'chat-model' },
    },
    uses: [],
    protocols: [
      { id: 'openai', label: 'OpenAI', hint: '', uses: ['chat', 'vision', 'tts', 'image'], list_models: true, base_example: '' },
      { id: 'openai-vision', label: '视觉兼容', hint: '', uses: ['vision'], list_models: false, base_example: '' },
      { id: 'sapi', label: '本机语音', hint: '', uses: ['tts'], list_models: false, needs_base: false, needs_key: false, needs_model: false, base_example: '' },
      { id: 'ali_nls', label: '阿里 NLS', hint: '', uses: ['tts'], list_models: false, needs_model: false, key_label: 'AccessToken', key2_label: 'AppKey', base_example: '' },
    ],
    presets: {},
    ...overrides,
  };
}

describe('deriveCreationModelCapabilities', () => {
  it('projects a compatible assignment and strips addresses and credentials', () => {
    const result = deriveCreationModelCapabilities(hubFixture(), 'chat');

    expect(result).toMatchObject({
      use: 'chat', configured: true, reason: '配置齐全',
      assignment: { providerId: 'relay', providerName: '兼容中转', modelId: 'chat-model', protocol: 'openai' },
    });
    expect(JSON.stringify(result)).not.toContain('private.example');
    expect(JSON.stringify(result)).not.toContain('sk-secret');
    expect(JSON.stringify(result)).not.toContain('****');
  });

  it('uses the model protocol override and only offers models tagged for the use', () => {
    const vision = deriveCreationModelCapabilities(hubFixture(), 'vision');
    const chat = deriveCreationModelCapabilities(hubFixture(), 'chat');

    expect(vision.assignment?.protocol).toBe('openai-vision');
    expect(vision.options.some((option) => option.modelId === 'vision-model' && option.configured)).toBe(true);
    expect(chat.options.some((option) => option.modelId === 'unlabelled-model')).toBe(false);
  });

  it('lists only compatible candidates and distinguishes missing keys from compatibility', () => {
    const result = deriveCreationModelCapabilities(hubFixture(), 'chat');

    expect(result.options.some((option) => option.modelId === 'incompatible-model')).toBe(false);
    expect(result.options.find((option) => option.modelId === 'ready-model')).toMatchObject({
      configured: false, reason: '密钥未配置',
    });
    expect(result.options.find((option) => option.modelId === 'chat-model')?.configured).toBe(true);
  });

  it('allows no-model protocols and checks every required credential', () => {
    const result = deriveCreationModelCapabilities(hubFixture(), 'tts');

    expect(result.assignment).toMatchObject({ providerId: 'native-tts', modelId: '', protocol: 'sapi' });
    expect(result.configured).toBe(true);
    expect(result.options.find((option) => option.protocol === 'ali_nls')).toMatchObject({
      configured: false, reason: '第二密钥未配置',
    });
  });

  it('reports stale provider, model, protocol and incompatible bindings', () => {
    for (const [patch, reason] of [
      [{ assignments: { chat: { provider: 'missing', model: 'x' } } }, '已绑定服务商不存在'],
      [{ assignments: { chat: { provider: 'relay', model: '' } } }, '已绑定模型未配置'],
      [{ assignments: { chat: { provider: 'relay', model: 'vision-model' } }, protocols: hubFixture().protocols.filter((item) => item.id !== 'openai-vision') }, '已绑定协议未配置'],
      [{ assignments: { chat: { provider: 'relay', model: 'incompatible-model' } } }, '已绑定配置与用途不兼容'],
    ] as Array<[Partial<ModelHub>, string]>) {
      const result = deriveCreationModelCapabilities(hubFixture(patch), 'chat');
      expect(result).toMatchObject({ configured: false, reason, assignment: null });
    }
  });

  it('accepts a manually entered model when its provider protocol supports the use', () => {
    const hub = hubFixture({ assignments: { chat: { provider: 'relay', model: 'custom-model' } } });
    const result = deriveCreationModelCapabilities(hub, 'chat');

    expect(result.assignment).toMatchObject({ modelId: 'custom-model', protocol: 'openai' });
    expect(result.configured).toBe(true);
    expect(result.options.filter(option => option.providerId === 'relay' && option.modelId === 'custom-model'))
      .toHaveLength(1);
  });

  it.each(['ali_nls', 'tc3'])('checks stored, cleared and replaced secondary credentials for %s', protocol => {
    const hub = hubFixture();
    const provider = hub.providers.find(item => item.id === 'multi-key')!;
    hub.protocols.push({ ...hub.protocols.find(item => item.id === 'ali_nls')!, id: protocol });
    provider.protocol = protocol;
    hub.assignments.tts = { provider: provider.id, model: '' };
    expect(deriveCreationModelCapabilities(hub, 'tts').configured).toBe(false);
    provider.api_key2_set = true;
    expect(deriveCreationModelCapabilities(hub, 'tts').configured).toBe(true);
    provider.clear_api_key2 = true;
    expect(deriveCreationModelCapabilities(hub, 'tts')).toMatchObject({ configured: false, reason: '第二密钥未配置' });
    provider.api_key2 = 'new-second-key';
    expect(deriveCreationModelCapabilities(hub, 'tts').configured).toBe(true);
  });

  it('applies credential clearing before stored flags and accepts replacement input', () => {
    const hub = hubFixture();
    const provider = hub.providers[0];
    provider.api_key = '';
    provider.clear_api_key = true;
    expect(deriveCreationModelCapabilities(hub, 'chat')).toMatchObject({ configured: false, reason: '密钥未配置' });
    provider.api_key = 'replacement-key';
    expect(deriveCreationModelCapabilities(hub, 'chat').configured).toBe(true);
  });

  it('uses real protocol overrides and keeps optional secondary credentials optional', () => {
    const hub = hubFixture();
    hub.protocols.push({ id: 'crun', label: 'Crun', hint: '', uses: ['video_t2v', 'tts'], list_models: false, base_example: '' });
    hub.providers[0].models.push({ id: 'private-video', kinds: ['video_t2v'], protocol: 'crun' });
    hub.assignments.video_t2v = { provider: 'relay', model: 'private-video' };
    expect(deriveCreationModelCapabilities(hub, 'video_t2v')).toMatchObject({
      configured: true, assignment: { protocol: 'crun', modelId: 'private-video' },
    });
    hub.protocols.push({ id: 'minimax', label: 'MiniMax', hint: '', uses: ['tts'],
      list_models: false, key2_label: 'GroupId（可选）', base_example: '' });
    hub.providers[0].models.push({ id: 'speech-2.8-hd', kinds: ['tts'], protocol: 'minimax' });
    hub.assignments.tts = { provider: 'relay', model: 'speech-2.8-hd' };
    expect(deriveCreationModelCapabilities(hub, 'tts').configured).toBe(true);
  });

  it('distinguishes an unset binding and unloaded hub', () => {
    expect(deriveCreationModelCapabilities(null, 'image')).toMatchObject({
      configured: false, reason: '模型配置未加载', assignment: null, options: [],
    });
    expect(deriveCreationModelCapabilities(hubFixture(), 'image')).toMatchObject({
      configured: false, reason: '用途未绑定', assignment: null,
    });
  });
});
