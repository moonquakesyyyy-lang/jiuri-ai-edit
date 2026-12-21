/**
 * 模型配置中心（浅色两栏）：服务商 + 显式协议 + 用途分配。
 *
 * 盯老大定的规矩：
 *  - 协议由用户在下拉里显式选，界面不按地址替用户改协议；
 *  - 换协议后，这家承担不了的用途当场解绑，不留到保存时被后端拦；
 *  - 用途分配只列协议支持该用途的服务商；
 *  - 拉模型：OpenAI 兼容走拉取，私有协议给常见清单；目录外的 ID 也能手输；
 *  - 保存一次带上整份配置；密钥留空 = 不改，绝不把掩码当真值回传。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createPinia, setActivePinia } from 'pinia';
import { flushPromises, mount } from '@vue/test-utils';
import ModelHubPanel from '../components/settings/ModelHubPanel.vue';
import { apiClient } from '../services/api-client';
import { legacyApi } from '../services/legacy-api';
import type { HubFetchResult, ModelHub } from '../types/api';

const PROTOCOLS = [
  { id: 'openai', label: 'OpenAI 兼容', hint: '中转站通用', uses: ['chat', 'vision', 'tts', 'image'], list_models: true, base_example: 'https://api.example.com/v1' },
  { id: 'crun', label: 'Crun 任务式（CreateTask / TaskInfo）', hint: 'Crun 及同协议中转', uses: ['tts', 'video_t2v', 'video_i2v', 'video_r2v'], list_models: false, list_optional: true, base_example: 'https://api.crun.ai' },
  { id: 'sapi', label: '本机语音（Windows，免密钥）', hint: '应急', uses: ['tts'], list_models: false, base_example: '', needs_base: false, needs_key: false },
];

function hubFixture(over: Partial<ModelHub> = {}): ModelHub {
  return {
    providers: [
      { id: 'my-relay', name: '我的中转', base_url: 'https://relay.example.com/v1', protocol: 'openai',
        api_key_set: true, api_key_masked: 'sk-r****6789', models: [{ id: 'gpt-4o', kinds: ['chat', 'vision'] }] },
      { id: 'relay-crun', name: '中转·Crun', base_url: 'https://relay.example.com', protocol: 'crun',
        api_key_set: true, api_key_masked: 'ak_r****4321',
        models: [{ id: 'qwen3-tts/speech-synthesis', kinds: ['tts'] }, { id: 'bytedance/seedance2-5-t2v', kinds: ['video_t2v'] }] },
    ],
    assignments: {
      chat: { provider: 'my-relay', model: 'gpt-4o' },
      tts: { provider: 'relay-crun', model: 'qwen3-tts/speech-synthesis', voice: 'Cherry' },
    },
    uses: [
      { id: 'chat', label: '对话 / 写文案' }, { id: 'vision', label: '看图 / 拆解参考片' },
      { id: 'tts', label: '配音' }, { id: 'video_t2v', label: '文生视频' },
      { id: 'video_i2v', label: '图生视频' }, { id: 'video_r2v', label: '参考生视频' },
    ],
    protocols: PROTOCOLS as any,
    presets: { crun: [{ id: 'bytedance/seedance2-5-i2v', kinds: ['video_i2v'] }] },
    ...over,
  };
}

async function mountPanel(hub = hubFixture()) {
  vi.spyOn(apiClient, 'getModelHub').mockResolvedValue(JSON.parse(JSON.stringify(hub)));
  const wrapper = mount(ModelHubPanel);
  await flushPromises();
  return wrapper;
}

function navTo(wrapper: any, name: string) {
  const item = wrapper.findAll('[data-testid="hub-nav-provider"]').find((b: any) => b.text().includes(name));
  return item!.trigger('click');
}

function clearStoredKey(wrapper: any) {
  return wrapper.findAll('button').find((b: any) => b.text() === '清除已存')!.trigger('click');
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: Error) => void;
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

function useRow(wrapper: any, use: string) {
  return wrapper.get(`[data-testid="hub-use-${use}"]`);
}

function providerOptions(wrapper: any, use: string): string[] {
  return useRow(wrapper, use).get('[data-testid="hub-use-provider"]').findAll('option').map((o: any) => o.text());
}

beforeEach(() => {
  vi.spyOn(apiClient, 'resolveModelConnection').mockImplementation(async ({ base_url, category }) => ({
    status: category === 'video' ? 'needs_configuration' : 'resolved', base_url,
    protocol: category === 'video' ? undefined : 'openai', list_protocol: 'openai', list_models: true,
    reason: category === 'video' ? '需要接口说明' : '按兼容格式匹配', evidence: 'test-assumption',
  }));
  vi.spyOn(globalThis, 'fetch').mockRejectedValue(new Error('模型面板测试禁止网络请求'));
  setActivePinia(createPinia());
  (window as any).__JIURI_BOOTSTRAP__ = { apiBaseUrl: 'http://127.0.0.1:8760', sessionToken: 't', desktop: false, frontendMode: 'dist', appVersion: '2' };
});

afterEach(() => {
  vi.restoreAllMocks();
  delete (window as any).__JIURI_BOOTSTRAP__;
});

describe('模型配置中心', () => {
  it('新建默认自动识别，隐藏协议，规范地址后添加模型并保存', async () => {
    vi.mocked(apiClient.resolveModelConnection).mockResolvedValue({
      status: 'resolved', base_url: 'https://api.crun.ai', protocol: 'crun',
      list_protocol: 'crun', list_models: false, reason: '已匹配视频生成接口', evidence: 'known-host',
    });
    const save = vi.spyOn(apiClient, 'saveModelHub').mockResolvedValue({ ...hubFixture(), attached: true });
    const wrapper = await mountPanel();
    await wrapper.get('[data-testid="hub-add-provider"]').trigger('click');
    expect((wrapper.get('[data-testid="hub-connection-mode"]').element as HTMLSelectElement).value).toBe('auto');
    expect(wrapper.get('[data-testid="hub-advanced-fields"]').attributes('style')).toContain('display: none');
    await wrapper.get('[data-testid="hub-field-category"]').setValue('video');
    await wrapper.get('[data-testid="hub-field-base"]').setValue('https://api.crun.ai/api/v1/client/job/CreateTask');
    await wrapper.get('[data-testid="hub-new-model"]').setValue('vendor/private-video');
    await wrapper.get('[data-testid="hub-new-model"]').trigger('keydown', { key: 'Enter' });
    await flushPromises();
    expect(apiClient.resolveModelConnection).toHaveBeenCalledWith({
      base_url: 'https://api.crun.ai/api/v1/client/job/CreateTask', category: 'video', model_id: 'vendor/private-video',
    });
    expect(wrapper.findAll('[data-testid="hub-model"]')).toHaveLength(1);
    await wrapper.get('[data-testid="hub-save"]').trigger('click');
    await flushPromises();
    expect(save.mock.calls[0][0].providers.at(-1)).toMatchObject({ base_url: 'https://api.crun.ai', protocol: 'crun', list_models: false });
    wrapper.unmount();
  });

  it('陌生视频地址识别不明确时保留输入，不添加或保存错误协议', async () => {
    const save = vi.spyOn(apiClient, 'saveModelHub');
    const wrapper = await mountPanel();
    await wrapper.get('[data-testid="hub-add-provider"]').trigger('click');
    await wrapper.get('[data-testid="hub-field-category"]').setValue('video');
    await wrapper.get('[data-testid="hub-field-base"]').setValue('https://unknown.example/api');
    await wrapper.get('[data-testid="hub-new-model"]').setValue('unknown-video');
    await wrapper.get('[data-testid="hub-new-model"]').trigger('keydown', { key: 'Enter' });
    await flushPromises();
    expect(wrapper.findAll('[data-testid="hub-model"]')).toHaveLength(0);
    expect(wrapper.get('[data-testid="hub-connection-note"]').text()).toContain('需要接口说明');
    await wrapper.get('[data-testid="hub-save"]').trigger('click');
    await flushPromises();
    expect(save).not.toHaveBeenCalled();
    expect((wrapper.get('[data-testid="hub-new-model"]').element as HTMLInputElement).value).toBe('unknown-video');
    wrapper.unmount();
  });

  it('模型用途筛选与删除清理保持一致，本机语音不需要虚构模型名', async () => {
    const fixture = hubFixture();
    fixture.providers.push({ id: 'local', name: '本机', base_url: '', protocol: 'sapi', models: [] });
    const save = vi.spyOn(apiClient, 'saveModelHub').mockResolvedValue({ ...fixture, attached: true });
    const wrapper = await mountPanel(fixture);
    expect(providerOptions(wrapper, 'tts')).toContain('本机');
    await useRow(wrapper, 'tts').get('[data-testid="hub-use-provider"]').setValue('relay-crun');
    expect(useRow(wrapper, 'tts').findAll('datalist option').map((item: { attributes: (name: string) => string }) => item.attributes('value')))
      .toEqual(['qwen3-tts/speech-synthesis']);
    await navTo(wrapper, '中转·Crun');
    const model = wrapper.findAll('[data-testid="hub-model"]').find((item) => item.text().includes('qwen3-tts'))!;
    await model.get('button[title="从目录移除"]').trigger('click');
    await wrapper.get('[data-testid="hub-nav-uses"]').trigger('click');
    expect((useRow(wrapper, 'tts').get('[data-testid="hub-use-model"]').element as HTMLInputElement).value).toBe('');
    await useRow(wrapper, 'tts').get('[data-testid="hub-use-provider"]').setValue('local');
    await wrapper.get('[data-testid="hub-save"]').trigger('click');
    await flushPromises();
    expect(save.mock.calls[0][0].assignments.tts).toMatchObject({ provider: 'local', model: '' });
    wrapper.unmount();
  });

  it('保留关闭列表与新建类型，拒绝重复服务商ID', async () => {
    const wrapper = await mountPanel();
    await navTo(wrapper, '我的中转');
    await wrapper.get('[data-testid="hub-field-list-protocol"]').setValue('__none__');
    await wrapper.get('[data-testid="hub-field-category"]').setValue('image');
    await navTo(wrapper, '中转·Crun');
    await navTo(wrapper, '我的中转');
    expect((wrapper.get('[data-testid="hub-field-category"]').element as HTMLSelectElement).value).toBe('image');
    expect(wrapper.get('[data-testid="hub-fetch"]').attributes('disabled')).toBeDefined();
    await wrapper.get('[data-testid="hub-field-id"]').setValue('relay-crun');
    expect(wrapper.get('[data-testid="hub-message"]').text()).toContain('必须唯一');
    expect(wrapper.findAll('[data-testid="hub-nav-provider"]')).toHaveLength(2);
    wrapper.unmount();
  });

  it('保存成功但重读失败时保留输入并显示真实状态', async () => {
    vi.spyOn(apiClient, 'saveModelHub').mockResolvedValue({ ...hubFixture(), attached: true });
    const wrapper = await mountPanel();
    await navTo(wrapper, '我的中转');
    await wrapper.get('[data-testid="hub-field-name"]').setValue('修改后的名称');
    vi.mocked(apiClient.getModelHub).mockRejectedValue(new Error('readback offline'));
    await wrapper.get('[data-testid="hub-save"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="hub-message"]').text()).toContain('重新读取失败');
    expect((wrapper.get('[data-testid="hub-field-name"]').element as HTMLInputElement).value).toBe('修改后的名称');
    wrapper.unmount();
  });

  it('截图中的看图类型与 CreateTask 地址组合会提示修正并阻止错误请求', async () => {
    const fetchModels = vi.spyOn(apiClient, 'fetchHubModels');
    const probe = vi.spyOn(legacyApi, 'modelTest');
    const save = vi.spyOn(apiClient, 'saveModelHub');
    const wrapper = await mountPanel();
    await wrapper.get('[data-testid="hub-add-provider"]').trigger('click');
    await wrapper.get('[data-testid="hub-connection-mode"]').setValue('manual');
    await wrapper.get('[data-testid="hub-field-category"]').setValue('vision');
    await wrapper.get('[data-testid="hub-field-base"]').setValue('https://api.crun.ai/api/v1/client/job/CreateTask');
    expect(wrapper.text()).toContain('制作新视频请选择');
    expect(wrapper.find('[data-testid="hub-endpoint-warning"]').exists()).toBe(true);
    expect(wrapper.get('[data-testid="hub-fetch"]').attributes('disabled')).toBeDefined();
    expect(wrapper.get('[data-testid="hub-probe"]').attributes('disabled')).toBeDefined();
    await wrapper.get('[data-testid="hub-save"]').trigger('click');
    expect(save).not.toHaveBeenCalled();
    expect(fetchModels).not.toHaveBeenCalled();
    expect(probe).not.toHaveBeenCalled();
    await wrapper.get('[data-testid="hub-fix-task-endpoint"]').trigger('click');
    expect((wrapper.get('[data-testid="hub-field-base"]').element as HTMLInputElement).value).toBe('https://api.crun.ai');
    expect((wrapper.get('[data-testid="hub-field-category"]').element as HTMLSelectElement).value).toBe('video');
    expect((wrapper.get('[data-testid="hub-field-protocol"]').element as HTMLSelectElement).value).toBe('crun');
    expect(wrapper.find('[data-testid="hub-probe"]').exists()).toBe(false);
    expect(wrapper.text()).not.toContain('+ gpt-');
    wrapper.unmount();
  });

  it('陌生中转站按类型添加多种模型，列表鉴权与视频调用格式独立保存', async () => {
    const initial = hubFixture({ providers: [], assignments: {} });
    const save = vi.spyOn(apiClient, 'saveModelHub').mockImplementation(async (body) => {
      const stored = { ...initial, ...body, attached: true } as ModelHub;
      vi.mocked(apiClient.getModelHub).mockResolvedValue(stored);
      return JSON.parse(JSON.stringify(stored));
    });
    const fetchModels = vi.spyOn(apiClient, 'fetchHubModels').mockResolvedValue({
      models: [{ id: 'private-video', protocol: 'openai', kinds: ['video_t2v'] }],
      presets: [], error: null,
    });
    const wrapper = await mountPanel(initial);
    await wrapper.get('[data-testid="hub-add-provider"]').trigger('click');
    await wrapper.get('[data-testid="hub-connection-mode"]').setValue('manual');
    await wrapper.get('[data-testid="hub-field-name"]').setValue('新接入中转');
    await wrapper.get('[data-testid="hub-field-base"]').setValue('https://unseen-relay.example/v1');
    await wrapper.get('[data-testid="hub-new-model"]').setValue('private-chat');
    await wrapper.get('[data-testid="hub-new-model"]').trigger('keydown', { key: 'Enter' });
    await wrapper.get('[data-testid="hub-field-category"]').setValue('video');
    expect(wrapper.get('[data-testid="hub-field-protocol"]').findAll('option').map((item) => item.attributes('value'))).toEqual(['crun']);
    expect((wrapper.get('[data-testid="hub-field-list-protocol"]').element as HTMLSelectElement).value).toBe('openai');
    await wrapper.get('[data-testid="hub-fetch"]').trigger('click');
    await flushPromises();
    expect(fetchModels).toHaveBeenCalledWith(expect.objectContaining({
      base_url: 'https://unseen-relay.example/v1', protocol: 'openai',
    }));
    for (const type of ['tts', 'image']) {
      await wrapper.get('[data-testid="hub-field-category"]').setValue(type);
      if ((wrapper.get('[data-testid="hub-field-protocol"]').element as HTMLSelectElement).value !== 'openai') {
        await wrapper.get('[data-testid="hub-field-protocol"]').setValue('openai');
      }
      await wrapper.get('[data-testid="hub-new-model"]').setValue(`private-${type}`);
      await wrapper.get('[data-testid="hub-new-model"]').trigger('keydown', { key: 'Enter' });
    }
    await wrapper.get('[data-testid="hub-save"]').trigger('click');
    await flushPromises();
    expect(save.mock.calls[0][0].providers[0]).toMatchObject({
      base_url: 'https://unseen-relay.example/v1', list_protocol: 'openai',
      models: [
        { id: 'private-chat', protocol: 'openai', kinds: ['chat'] },
        { id: 'private-video', protocol: 'crun', kinds: ['video_t2v'] },
        { id: 'private-tts', protocol: 'openai', kinds: ['tts'] },
        { id: 'private-image', protocol: 'openai', kinds: ['image'] },
      ],
    });
    const models = wrapper.findAll('[data-testid="hub-model"]');
    expect(models.map((item) => (item.get('[data-testid="hub-model-category"]').element as HTMLSelectElement).value))
      .toEqual(['chat', 'video', 'tts', 'image']);
    await wrapper.get('[data-testid="hub-nav-uses"]').trigger('click');
    expect(providerOptions(wrapper, 'video_t2v')).toContain('新接入中转');
    expect(providerOptions(wrapper, 'chat')).toContain('新接入中转');
    wrapper.unmount();
  });

  it('读取完成后才开放编辑，新增服务商输入保持可保存', async () => {
    const pending = deferred<ModelHub>();
    vi.spyOn(apiClient, 'getModelHub').mockReturnValue(pending.promise);
    const save = vi.spyOn(apiClient, 'saveModelHub').mockResolvedValue({ ...hubFixture(), attached: true });
    const wrapper = mount(ModelHubPanel);
    await flushPromises();
    expect(wrapper.get('[data-testid="hub-loading"]').text()).toContain('正在读取');
    expect(wrapper.find('[data-testid="hub-add-provider"]').exists()).toBe(false);
    expect(wrapper.get('[data-testid="hub-save"]').attributes('disabled')).toBeDefined();
    pending.resolve(hubFixture());
    await flushPromises();
    await wrapper.get('[data-testid="hub-add-provider"]').trigger('click');
    await wrapper.get('[data-testid="hub-field-name"]').setValue('本机验收对话');
    await wrapper.get('[data-testid="hub-field-base"]').setValue('http://127.0.0.1:12345/v1');
    await wrapper.get('[data-testid="hub-save"]').trigger('click');
    await flushPromises();
    expect(save).toHaveBeenCalledWith(expect.objectContaining({
      providers: expect.arrayContaining([expect.objectContaining({
        name: '本机验收对话', base_url: 'http://127.0.0.1:12345/v1', protocol: 'openai',
      })]),
    }));
    wrapper.unmount();
  });

  it('左栏列出服务商与协议，默认打开用途分配', async () => {
    const wrapper = await mountPanel();
    const nav = wrapper.findAll('[data-testid="hub-nav-provider"]');
    expect(nav.map((n) => n.text())).toEqual([
      expect.stringContaining('我的中转'),
      expect.stringContaining('中转·Crun'),
    ]);
    expect(nav[1].text()).toContain('2 个模型');
    expect(wrapper.find('[data-testid="hub-uses"]').exists()).toBe(true);
    wrapper.unmount();
  });

  it('用途分配只列协议支持该用途的服务商（OpenAI 兼容不出现在文生视频里）', async () => {
    const wrapper = await mountPanel();
    expect(providerOptions(wrapper, 'video_t2v')).toEqual(['不使用', '中转·Crun']);
    expect(providerOptions(wrapper, 'chat')).toEqual(['不使用', '我的中转']);
    wrapper.unmount();
  });

  it('中转地址选 Crun 协议：界面原样保留用户选的协议，不按地址改', async () => {
    const wrapper = await mountPanel();
    await navTo(wrapper, '中转·Crun');
    const select = wrapper.get('[data-testid="hub-field-protocol"]').element as HTMLSelectElement;
    expect(select.value).toBe('crun');
    expect((wrapper.get('[data-testid="hub-field-base"]').element as HTMLInputElement).value)
      .toBe('https://relay.example.com');
    expect(wrapper.text()).toContain('API 地址和名称自由填写');
    wrapper.unmount();
  });

  it('换协议后，这家承担不了的用途当场解绑', async () => {
    const wrapper = await mountPanel();
    await navTo(wrapper, '中转·Crun');
    await wrapper.get('[data-testid="hub-field-protocol"]').setValue('openai');
    // openai 能配音，所以 tts 保留；但 seedance 的 video_t2v 标签被摘掉
    await wrapper.get('[data-testid="hub-nav-uses"]').trigger('click');
    expect((useRow(wrapper, 'tts').get('[data-testid="hub-use-provider"]').element as HTMLSelectElement).value)
      .toBe('relay-crun');
    await navTo(wrapper, '中转·Crun');
    await wrapper.get('[data-testid="hub-field-protocol"]').setValue('sapi');
    await wrapper.get('[data-testid="hub-nav-uses"]').trigger('click');
    // sapi 只能配音：对话那一行里它不出现
    expect(providerOptions(wrapper, 'chat')).not.toContain('中转·Crun');
    wrapper.unmount();
  });

  it('Crun 可尝试拉取列表，仍给常见模型一键加入目录；也能手输', async () => {
    const wrapper = await mountPanel();
    await navTo(wrapper, '中转·Crun');
    expect(wrapper.get('[data-testid="hub-fetch"]').attributes('disabled')).toBeDefined();
    await wrapper.get('[data-testid="hub-enable-list"]').trigger('click');
    expect(wrapper.get('[data-testid="hub-fetch"]').attributes('disabled')).toBeUndefined();
    await wrapper.get('[data-testid="hub-preset"]').trigger('click');
    await wrapper.get('[data-testid="hub-new-model"]').setValue('kling/kling-v2-t2v');
    await wrapper.get('[data-testid="hub-new-model"]').trigger('keydown', { key: 'Enter' });
    const ids = wrapper.findAll('[data-testid="hub-model"]').map((m) => m.text());
    expect(ids.some((t) => t.includes('bytedance/seedance2-5-i2v'))).toBe(true);
    expect(ids.some((t) => t.includes('kling/kling-v2-t2v'))).toBe(true);
    wrapper.unmount();
  });

  it('同一服务商可把视频模型改为 Crun 协议，对话模型保持 OpenAI', async () => {
    const save = vi.spyOn(apiClient, 'saveModelHub').mockResolvedValue({ ...hubFixture(), attached: true });
    const wrapper = await mountPanel(hubFixture({
      providers: [{ id: 'relay', name: '全能中转', base_url: 'https://relay.example.com/v1',
        protocol: 'openai', api_key_set: true,
        models: [{ id: 'gpt-4o', kinds: ['chat', 'vision'], protocol: 'openai' }] }],
      assignments: {},
    }));
    await navTo(wrapper, '全能中转');
    await wrapper.get('[data-testid="hub-new-model"]').setValue('bytedance/seedance2-5-t2v');
    await wrapper.get('[data-testid="hub-new-model"]').trigger('keydown', { key: 'Enter' });
    const model = wrapper.findAll('[data-testid="hub-model"]').find((m) => m.text().includes('seedance2-5-t2v'))!;
    await model.get('[data-testid="hub-model-category"]').setValue('video');
    await model.get('[data-testid="hub-model-protocol"]').setValue('crun');
    await wrapper.get('[data-testid="hub-nav-uses"]').trigger('click');
    expect(providerOptions(wrapper, 'video_t2v')).toContain('全能中转');
    expect(providerOptions(wrapper, 'chat')).toContain('全能中转');
    await useRow(wrapper, 'video_t2v').get('[data-testid="hub-use-provider"]').setValue('relay');
    await useRow(wrapper, 'video_t2v').get('[data-testid="hub-use-model"]').setValue('bytedance/seedance2-5-t2v');
    await wrapper.get('[data-testid="hub-save"]').trigger('click');
    await flushPromises();
    const body = save.mock.calls[0][0];
    expect(body.providers[0].protocol).toBe('openai');
    expect(body.providers[0].models).toEqual(expect.arrayContaining([
      expect.objectContaining({ id: 'gpt-4o', protocol: 'openai' }),
      expect.objectContaining({ id: 'bytedance/seedance2-5-t2v', protocol: 'crun' }),
    ]));
    expect(body.assignments.video_t2v).toEqual({ provider: 'relay', model: 'bytedance/seedance2-5-t2v' });
    wrapper.unmount();
  });

  it('预设模型带停用日期时显示标签，提示里写明原因', async () => {
    const wrapper = await mountPanel(hubFixture({
      presets: {
        openai: [{
          id: 'tts-1', kinds: ['tts'],
          deprecated: { until: '2027-01-06', note: '官方 /audio/speech 同时停用' },
        }],
      },
    }));
    await navTo(wrapper, '我的中转');
    const chip = wrapper.get('[data-testid="hub-preset"]');
    expect(chip.text()).toContain('tts-1');
    expect(chip.get('.mh-deprecated').text()).toContain('2027-01-06');
    expect(chip.attributes('title')).toContain('/audio/speech');
    await chip.trigger('click');
    const added = wrapper.findAll('[data-testid="hub-model"]').find((m) => m.text().includes('tts-1'));
    expect(added?.exists()).toBe(true);
    // 加入目录后预设胶囊变灰，停用提示必须跟着进目录行，否则用户再看不到
    expect(added!.get('.mh-deprecated').text()).toContain('2027-01-06');
    expect(added!.get('.mh-deprecated').attributes('title')).toContain('/audio/speech');
    wrapper.unmount();
  });

  it('用途行选了停用模型也给出提示，换成现役模型就消失', async () => {
    const wrapper = await mountPanel(hubFixture({
      presets: {
        openai: [
          { id: 'gpt-4o', kinds: ['chat', 'vision'] },
          { id: 'tts-1', kinds: ['tts'], deprecated: { until: '2027-01-06', note: '官方 /audio/speech 同时停用' } },
        ],
      },
      assignments: { tts: { provider: 'my-relay', model: '' } },
    }));
    const input = useRow(wrapper, 'tts').get('[data-testid="hub-use-model"]');
    await input.setValue('tts-1');
    const badge = useRow(wrapper, 'tts').get('.mh-use-deprecated');
    expect(badge.text()).toContain('2027-01-06');
    expect(badge.attributes('title')).toContain('/audio/speech');
    await input.setValue('gpt-4o');
    expect(useRow(wrapper, 'tts').find('.mh-use-deprecated').exists()).toBe(false);
    wrapper.unmount();
  });

  it('OpenAI 兼容：获取可用模型，回来的模型并进目录并带猜好的用途', async () => {
    const fetch = vi.spyOn(apiClient, 'fetchHubModels').mockResolvedValue({
      models: [{ id: 'gpt-4o', kinds: ['chat', 'vision'] }, { id: 'deepseek-chat', kinds: ['chat'] }, { id: 'tts-1', kinds: ['tts'] }],
      presets: [], error: null,
    });
    const wrapper = await mountPanel();
    await navTo(wrapper, '我的中转');
    await wrapper.get('[data-testid="hub-fetch"]').trigger('click');
    await flushPromises();
    expect(fetch).toHaveBeenCalledWith({ provider_id: 'my-relay', base_url: 'https://relay.example.com/v1', protocol: 'openai', list_models: true });
    expect(wrapper.findAll('[data-testid="hub-model"]').length).toBe(3);
    expect(wrapper.get('[data-testid="hub-fetch-note"]').text()).toContain('新加入目录 2 个');
    wrapper.unmount();
  });

  it('API 测试先说明单次调用成本并二次确认，之后走原引擎探测接口', async () => {
    const probe = vi.spyOn(legacyApi, 'modelTest').mockResolvedValue({
      ok: true, model: 'gpt-4o', latency_ms: 321, message: '连接成功',
    });
    const wrapper = await mountPanel();
    await navTo(wrapper, '我的中转');
    await wrapper.get('[data-testid="hub-probe"]').trigger('click');
    await flushPromises();
    expect(probe).not.toHaveBeenCalled();
    expect(wrapper.get('[data-testid="hub-probe-note"]').text()).toContain('按服务商当前价格结算');
    await wrapper.get('[data-testid="hub-probe"]').trigger('click');
    await flushPromises();
    expect(probe).toHaveBeenCalledWith(expect.objectContaining({
      profile: '', base_url: 'https://relay.example.com/v1',
      api_path: '/chat/completions', model: 'gpt-4o', api_key: '',
      probe_capabilities: false, timeout_seconds: 30,
    }));
    expect(wrapper.get('[data-testid="hub-probe-note"]').text()).toContain('321 ms');
    wrapper.unmount();
  });

  it('API 密钥掩码不会作为真实密钥提交到连通测试', async () => {
    const probe = vi.spyOn(legacyApi, 'modelTest').mockResolvedValue({ ok: true, model: 'gpt-4o' });
    const wrapper = await mountPanel(hubFixture({assignments: {}}));
    await navTo(wrapper, '我的中转');
    await wrapper.get('[data-testid="hub-probe"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="hub-probe-note"]').text()).toContain('未发送测试请求');
    await wrapper.get('[data-testid="hub-probe"]').trigger('click');
    await flushPromises();
    expect(probe).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it('修改已保存服务商的 API 地址后不回退使用旧密钥', async () => {
    const probe = vi.spyOn(legacyApi, 'modelTest').mockResolvedValue({ ok: true, model: 'gpt-4o' });
    const wrapper = await mountPanel();
    await navTo(wrapper, '我的中转');
    await wrapper.get('[data-testid="hub-field-base"]').setValue('https://new-relay.example.com/v1');
    await wrapper.get('[data-testid="hub-probe"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="hub-probe-note"]').text()).toContain('未发送测试请求');
    await wrapper.get('[data-testid="hub-probe"]').trigger('click');
    await flushPromises();
    expect(probe).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it('改服务商 ID 后拉取仍用已存 ID 找密钥，不额外发送 original_id', async () => {
    const fetch = vi.spyOn(apiClient, 'fetchHubModels').mockResolvedValue({ models: [], presets: [], error: null });
    const wrapper = await mountPanel();
    await navTo(wrapper, '我的中转');
    await wrapper.get('[data-testid="hub-field-id"]').setValue('relay-renamed');
    await wrapper.get('[data-testid="hub-fetch"]').trigger('click');
    await flushPromises();
    expect(fetch).toHaveBeenCalledWith({ provider_id: 'my-relay', base_url: 'https://relay.example.com/v1', protocol: 'openai', list_models: true });
    wrapper.unmount();
  });

  it('清除已存密钥后拉取明确传 clear_api_key，不能回退旧密钥', async () => {
    const fetch = vi.spyOn(apiClient, 'fetchHubModels').mockResolvedValue({ models: [], presets: [], error: null });
    const wrapper = await mountPanel();
    await navTo(wrapper, '我的中转');
    await clearStoredKey(wrapper);
    await wrapper.get('[data-testid="hub-fetch"]').trigger('click');
    await flushPromises();
    expect(fetch).toHaveBeenCalledWith({
      provider_id: 'my-relay', base_url: 'https://relay.example.com/v1', protocol: 'openai', list_models: true, clear_api_key: true,
    });
    wrapper.unmount();
  });

  it('清后填新主密钥：拉取和保存只提交新值，不带清除标记', async () => {
    const fetch = vi.spyOn(apiClient, 'fetchHubModels').mockResolvedValue({ models: [], presets: [], error: null });
    const save = vi.spyOn(apiClient, 'saveModelHub').mockResolvedValue({ ...hubFixture(), attached: true });
    const wrapper = await mountPanel();
    await navTo(wrapper, '我的中转');
    await clearStoredKey(wrapper);
    await wrapper.get('[data-testid="hub-field-key"]').setValue('  offline-test-key  ');
    await wrapper.get('[data-testid="hub-fetch"]').trigger('click');
    await flushPromises();
    expect(fetch.mock.calls[0][0]).toMatchObject({ api_key: 'offline-test-key' });
    expect(fetch.mock.calls[0][0]).not.toHaveProperty('clear_api_key');
    await wrapper.get('[data-testid="hub-save"]').trigger('click');
    await flushPromises();
    const provider = save.mock.calls[0][0].providers.find((p) => p.id === 'my-relay')!;
    expect(provider.api_key).toBe('offline-test-key');
    expect(provider).not.toHaveProperty('clear_api_key');
    wrapper.unmount();
  });

  it.each(['', '   '])('清后填新又删为空值 %j：拉取和保存仍保留明确清除意图', async (empty) => {
    const fetch = vi.spyOn(apiClient, 'fetchHubModels').mockResolvedValue({ models: [], presets: [], error: null });
    const save = vi.spyOn(apiClient, 'saveModelHub').mockResolvedValue({ ...hubFixture(), attached: true });
    const wrapper = await mountPanel();
    await navTo(wrapper, '我的中转');
    await clearStoredKey(wrapper);
    await wrapper.get('[data-testid="hub-field-key"]').setValue('offline-test-key');
    await wrapper.get('[data-testid="hub-field-key"]').setValue(empty);
    await wrapper.get('[data-testid="hub-fetch"]').trigger('click');
    await flushPromises();
    await wrapper.get('[data-testid="hub-save"]').trigger('click');
    await flushPromises();
    const provider = save.mock.calls[0][0].providers.find((p) => p.id === 'my-relay')!;
    expect(provider).toMatchObject({ clear_api_key: true });
    expect(provider).not.toHaveProperty('api_key');
    expect(fetch.mock.calls[0][0]).toMatchObject({ clear_api_key: true });
    expect(fetch.mock.calls[0][0]).not.toHaveProperty('api_key');
    wrapper.unmount();
  });

  it('拉取 A 期间切换 B：只更新 A 的目录，不把提示和常见模型显示在 B', async () => {
    const pending = deferred<HubFetchResult>();
    const fetch = vi.spyOn(apiClient, 'fetchHubModels').mockReturnValue(pending.promise);
    const wrapper = await mountPanel();
    await navTo(wrapper, '我的中转');
    await wrapper.get('[data-testid="hub-fetch"]').trigger('click');
    expect(fetch).toHaveBeenCalledTimes(1);
    await navTo(wrapper, '中转·Crun');
    pending.resolve({
      models: [{ id: 'deepseek-chat', kinds: ['chat'] }],
      presets: [{ id: 'only-a-preset', kinds: ['chat'] }], error: null,
    });
    await flushPromises();
    expect(wrapper.get('[data-testid="hub-catalog"]').text()).not.toContain('deepseek-chat');
    expect(wrapper.findAll('[data-testid="hub-model"]')).toHaveLength(2);
    expect(wrapper.find('[data-testid="hub-fetch-note"]').exists()).toBe(false);
    expect(wrapper.findAll('[data-testid="hub-preset"]').map((p) => p.text())).toEqual(['+ bytedance/seedance2-5-i2v']);
    await navTo(wrapper, '我的中转');
    const added = wrapper.findAll('[data-testid="hub-model"]').find((m) => m.text().includes('deepseek-chat'))!;
    expect(added.exists()).toBe(true);
    expect(added.findAll('.mh-kind.on').map((k) => k.text())).toEqual(['对话']);
    wrapper.unmount();
  });

  it.each([
    ['base', 'https://changed.example.com/v1'],
    ['list-protocol', 'crun'],
  ])('拉取未完成时修改 %s：丢弃旧目录、提示及常见模型', async (field, value) => {
    const pending = deferred<HubFetchResult>();
    vi.spyOn(apiClient, 'fetchHubModels').mockReturnValue(pending.promise);
    const wrapper = await mountPanel();
    await navTo(wrapper, '我的中转');
    await wrapper.get('[data-testid="hub-fetch"]').trigger('click');
    await wrapper.get(`[data-testid="hub-field-${field}"]`).setValue(value);
    pending.resolve({
      models: [{ id: 'stale-model', kinds: ['chat'] }],
      presets: [{ id: 'stale-preset', kinds: ['chat'] }], error: null,
    });
    await flushPromises();
    expect(wrapper.get('[data-testid="hub-catalog"]').text()).not.toContain('stale-model');
    expect(wrapper.findAll('[data-testid="hub-model"]')).toHaveLength(1);
    expect(wrapper.find('[data-testid="hub-fetch-note"]').exists()).toBe(false);
    expect(wrapper.text()).not.toContain('stale-preset');
    if (field === 'base') expect(wrapper.get('[data-testid="hub-fetch"]').attributes('disabled')).toBeUndefined();
    wrapper.unmount();
  });

  it('拉取期间删除服务商，即使另一服务商改用相同 ID 也丢弃返回结果', async () => {
    const pending = deferred<HubFetchResult>();
    vi.spyOn(apiClient, 'fetchHubModels').mockReturnValue(pending.promise);
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    const wrapper = await mountPanel();
    await navTo(wrapper, '我的中转');
    await wrapper.get('[data-testid="hub-fetch"]').trigger('click');
    await wrapper.get('[data-testid="hub-remove-provider"]').trigger('click');
    await navTo(wrapper, '中转·Crun');
    await wrapper.get('[data-testid="hub-field-id"]').setValue('my-relay');
    pending.resolve({ models: [{ id: 'deleted-provider-model', kinds: ['chat'] }], presets: [], error: null });
    await flushPromises();
    expect(wrapper.get('[data-testid="hub-catalog"]').text()).not.toContain('deleted-provider-model');
    expect(wrapper.find('[data-testid="hub-fetch-note"]').exists()).toBe(false);
    wrapper.unmount();
  });

  it.each(['current', 'switch', 'base'])('拉取失败提示仅显示在仍有效的发起服务商：%s', async (action) => {
    const pending = deferred<HubFetchResult>();
    vi.spyOn(apiClient, 'fetchHubModels').mockReturnValue(pending.promise);
    const wrapper = await mountPanel();
    await navTo(wrapper, '我的中转');
    await wrapper.get('[data-testid="hub-fetch"]').trigger('click');
    if (action === 'switch') await navTo(wrapper, '中转·Crun');
    if (action === 'base') await wrapper.get('[data-testid="hub-field-base"]').setValue('https://changed.example.com/v1');
    pending.reject(new Error('offline-fetch-error'));
    await flushPromises();
    if (action === 'current') {
      expect(wrapper.get('[data-testid="hub-fetch-note"]').text()).toContain('offline-fetch-error');
    } else {
      expect(wrapper.find('[data-testid="hub-fetch-note"]').exists()).toBe(false);
    }
    wrapper.unmount();
  });

  it('添加服务商 → 填表 → 分配用途 → 保存：整份配置一次提交，密钥留空不回传', async () => {
    const save = vi.spyOn(apiClient, 'saveModelHub').mockResolvedValue({ ...hubFixture(), attached: true });
    const wrapper = await mountPanel();
    await wrapper.get('[data-testid="hub-add-provider"]').trigger('click');
    await wrapper.get('[data-testid="hub-connection-mode"]').setValue('manual');
    await wrapper.get('[data-testid="hub-field-id"]').setValue('acme');
    await wrapper.get('[data-testid="hub-field-id"]').trigger('change');
    await wrapper.get('[data-testid="hub-field-name"]').setValue('Acme 网关');
    await wrapper.get('[data-testid="hub-field-category"]').setValue('video');
    await wrapper.get('[data-testid="hub-field-protocol"]').setValue('crun');
    await wrapper.get('[data-testid="hub-field-base"]').setValue('https://acme.example.com');
    await wrapper.get('[data-testid="hub-field-key"]').setValue('ak_acme_secret');
    await wrapper.get('[data-testid="hub-new-model"]').setValue('bytedance/seedance2-5-i2v');
    await wrapper.get('[data-testid="hub-new-model"]').trigger('keydown', { key: 'Enter' });

    await wrapper.get('[data-testid="hub-nav-uses"]').trigger('click');
    await useRow(wrapper, 'video_i2v').get('[data-testid="hub-use-provider"]').setValue('acme');
    await useRow(wrapper, 'video_i2v').get('[data-testid="hub-use-model"]').setValue('bytedance/seedance2-5-i2v');
    await wrapper.get('[data-testid="hub-save"]').trigger('click');
    await flushPromises();

    const body = save.mock.calls[0][0];
    const acme = body.providers.find((p) => p.id === 'acme')!;
    expect(acme).toMatchObject({ protocol: 'crun', base_url: 'https://acme.example.com', api_key: 'ak_acme_secret' });
    const relay = body.providers.find((p) => p.id === 'my-relay')!;
    expect(relay).not.toHaveProperty('api_key');                 // 没改密钥 = 不回传
    expect(JSON.stringify(body)).not.toContain('****');           // 掩码绝不当真值
    expect(body.assignments.video_i2v).toEqual({ provider: 'acme', model: 'bytedance/seedance2-5-i2v' });
    expect(body.assignments.tts?.voice).toBe('Cherry');
    expect(wrapper.get('[data-testid="hub-message"]').text()).toContain('已写入剪辑引擎');
    wrapper.unmount();
  });

  it('改服务商 ID 时，用途分配跟着改名，不留悬空引用', async () => {
    const save = vi.spyOn(apiClient, 'saveModelHub').mockResolvedValue({ ...hubFixture(), attached: true });
    const wrapper = await mountPanel();
    await navTo(wrapper, '我的中转');
    await wrapper.get('[data-testid="hub-field-id"]').setValue('relay-main');
    await wrapper.get('[data-testid="hub-field-id"]').trigger('change');
    await wrapper.get('[data-testid="hub-save"]').trigger('click');
    await flushPromises();
    expect(save.mock.calls[0][0].assignments.chat?.provider).toBe('relay-main');
    wrapper.unmount();
  });

  it('保存等待期间锁定表单，失败后保留输入并恢复编辑', async () => {
    const pending = deferred<ModelHub>();
    vi.spyOn(apiClient, 'saveModelHub').mockReturnValue(pending.promise);
    const wrapper = await mountPanel();
    await navTo(wrapper, '我的中转');
    await wrapper.get('[data-testid="hub-field-name"]').setValue('新的服务商名称');
    await wrapper.get('[data-testid="hub-save"]').trigger('click');

    const fields = wrapper.get('fieldset');
    expect(fields.attributes('disabled')).toBeDefined();
    expect(fields.attributes('aria-busy')).toBe('true');
    expect(wrapper.get('[data-testid="hub-save"]').text()).toContain('正在保存');
    pending.reject(new Error('原引擎启动超时'));
    await flushPromises();

    expect(fields.attributes('disabled')).toBeUndefined();
    expect((wrapper.get('[data-testid="hub-field-name"]').element as HTMLInputElement).value).toBe('新的服务商名称');
    expect(wrapper.get('[data-testid="hub-message"]').text()).toContain('原引擎启动超时');
    expect(wrapper.text()).toContain('有未保存的修改');
    wrapper.unmount();
  });

  it('删除服务商会清掉用到它的用途', async () => {
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    const save = vi.spyOn(apiClient, 'saveModelHub').mockResolvedValue({ ...hubFixture(), attached: true });
    const wrapper = await mountPanel();
    await navTo(wrapper, '中转·Crun');
    await wrapper.get('[data-testid="hub-remove-provider"]').trigger('click');
    await wrapper.get('[data-testid="hub-save"]').trigger('click');
    await flushPromises();
    const body = save.mock.calls[0][0];
    expect(body.providers.map((p) => p.id)).toEqual(['my-relay']);
    expect(body.assignments.tts?.provider).toBe('');
    wrapper.unmount();
  });

  it('后端拒绝时把原因原样显示；引擎没就绪时说清楚要再保存一次', async () => {
    const save = vi.spyOn(apiClient, 'saveModelHub')
      .mockRejectedValueOnce(new Error('「文生视频」不能用服务商「我的中转」：它的协议「OpenAI 兼容」不支持这个用途'))
      .mockResolvedValueOnce({ ...hubFixture(), attached: false });
    const wrapper = await mountPanel();
    await wrapper.get('[data-testid="hub-save"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="hub-message"]').text()).toContain('不支持这个用途');
    await wrapper.get('[data-testid="hub-save"]').trigger('click');
    await flushPromises();
    expect(save).toHaveBeenCalledTimes(2);
    expect(wrapper.get('[data-testid="hub-message"]').text()).toContain('引擎就绪后再点一次保存');
    wrapper.unmount();
  });

  it('本机语音协议不要地址也不要密钥', async () => {
    const wrapper = await mountPanel(hubFixture({
      providers: [{ id: 'local', name: '本机', base_url: '', protocol: 'sapi', models: [] }],
      assignments: {},
    }));
    await navTo(wrapper, '本机');
    expect(wrapper.find('[data-testid="hub-field-base"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="hub-field-key"]').exists()).toBe(false);
    wrapper.unmount();
  });
});
