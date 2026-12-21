// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { nextTick } from 'vue';
import CreationGenerationPanel from '../components/agent/CreationGenerationPanel.vue';
import { desktopBridge } from '../services/desktop-bridge';
import { legacyApi } from '../services/legacy-api';
import { apiClient, ApiError } from '../services/api-client';
import type { ModelHub } from '../types/api';
import type { CreationGenerationUse } from '../types/legacy';

const modelHub: ModelHub = {
  providers: [{ id: 'books', name: '图书模型', base_url: 'https://models.example/v1', protocol: 'openai',
    api_key_set: true, models: [
      { id: 'image-model', kinds: ['image'] },
      { id: 'video-model', kinds: ['video_t2v'] },
      { id: 'chat-model', kinds: ['chat'] },
    ] }],
  assignments: { image: { provider: 'books', model: 'image-model' },
    video_t2v: { provider: 'books', model: 'video-model' }, chat: { provider: 'books', model: 'chat-model' } },
  uses: [], protocols: [{ id: 'openai', label: 'OpenAI', hint: '', uses: ['image', 'chat', 'video_t2v'],
    list_models: true, base_example: '' }], presets: {},
};

function capability(use: CreationGenerationUse) {
  return {
    ready: true, use, provider_id: 'books', model_id: use === 'chat' ? 'chat-model' : use === 'image' ? 'image-model' : 'video-model',
    protocol: 'openai', provider_signature: 'a'.repeat(64), capability_token: 'signed-token', expires_at: 9999999999,
    ...(use === 'image' ? { sizes: ['1024x1024', '1024x1536'], count_min: 1, count_max: 8 } : {
      duration_values: [6, 10], duration_min: 4, duration_max: 15,
      resolution_values: ['720P', '1080P'], default_resolution: '720P', aspect_values: ['16:9', '9:16'],
    }),
  } as const;
}

const wrappers: Array<ReturnType<typeof mount>> = [];
function render(use: CreationGenerationUse = 'image') {
  const wrapper = mount(CreationGenerationPanel, {
    props: { hub: modelHub, use, prompt: '生成图书阅读场景', outputDirectory: 'D:/图书成片', active: true },
  });
  wrappers.push(wrapper);
  return wrapper;
}

const storageKey = 'jiuri_creation_generation_recovery_v1:http://127.0.0.1:8000';

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(resolvePromise => { resolve = resolvePromise; });
  return { promise, resolve };
}

async function prepare(wrapper: ReturnType<typeof mount>) {
  await (wrapper.vm as any).$?.exposed?.prepare?.();
  await flushPromises();
}

async function confirm(wrapper: ReturnType<typeof mount>) {
  await wrapper.get('[data-testid="generation-fee-confirmed"]').setValue(true);
  await wrapper.get('[data-testid="generation-confirm"]').trigger('click');
  await flushPromises();
}

function readback(use: CreationGenerationUse, requestId: string, state = 'queued') {
  return { client_request_id: requestId, state: 'known', job_id: 'image-job-1', job: {
    id: 'image-job-1', job_id: 'image-job-1', client_request_id: requestId,
    module: use === 'image' ? 'image_gen' : 'video_gen',
    module_id: use === 'image' ? 'image_gen' : 'video_gen', name: '生成', status: state, state,
    progress: 0, message: '', created_at: '', started_at: '', finished_at: '',
    outputs: state === 'done' ? ['D:/输出/result.png'] : [],
    result: null, error: '', interrupted: null, log_tail: [],
  } } as any;
}

beforeEach(() => {
  Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
  localStorage.clear();
  vi.spyOn(apiClient, 'getBootstrap').mockReturnValue({ apiBaseUrl: 'http://127.0.0.1:8000' } as any);
  vi.spyOn(apiClient, 'revokeBlobUrl').mockImplementation(() => {});
  vi.spyOn(apiClient, 'getSettings').mockResolvedValue({ output_dir: 'D:/输出' } as any);
  vi.spyOn(legacyApi, 'creationGenerationCapability').mockImplementation(async payload => capability(payload.use) as any);
  vi.spyOn(legacyApi, 'submitCreationGeneration').mockResolvedValue({ job_id: 'image-job-1', duplicate: false });
  vi.spyOn(legacyApi, 'creationGenerationChat').mockResolvedValue({ ok: true, reply: '一次性对话结果', provider_id: 'books', model_id: 'chat-model' });
  vi.spyOn(legacyApi, 'getCreationGenerationRequest').mockImplementation(async (use, requestId) =>
    use === 'chat' ? { client_request_id: requestId, state: 'unknown' } : readback(use, requestId));
  vi.spyOn(apiClient, 'getAuthenticatedBlobUrl').mockResolvedValue('blob:http://127.0.0.1:8000/generated');
  vi.spyOn(legacyApi, 'getJob').mockResolvedValue({ id: 'image-job-1' } as any);
  vi.spyOn(desktopBridge, 'pickFiles').mockResolvedValue(['D:/图书首帧.png']);
});

afterEach(() => {
  wrappers.splice(0).forEach(wrapper => wrapper.unmount());
  vi.restoreAllMocks();
  localStorage.clear();
});

describe('首页单次模型生成', () => {
  it('读取能力并要求费用确认后，按真实参数提交并追踪原任务', async () => {
    const wrapper = render();
    await flushPromises();
    await wrapper.get('[data-testid="generation-size"]').setValue('1024x1536');
    expect(legacyApi.creationGenerationCapability).toHaveBeenCalledWith({
      use: 'image', provider_id: 'books', model_id: 'image-model',
    });
    await wrapper.get('[data-testid="generation-count"]').setValue('3');
    await (wrapper.vm as any).$?.exposed?.prepare?.();
    await flushPromises();
    expect(wrapper.find('[data-testid="generation-error"]').exists()).toBe(false);
    await wrapper.get('[data-testid="generation-confirm"]').trigger('click');
    expect(legacyApi.submitCreationGeneration).not.toHaveBeenCalled();
    await wrapper.get('[data-testid="generation-fee-confirmed"]').setValue(true);
    await wrapper.get('[data-testid="generation-confirm"]').trigger('click');
    await flushPromises();
    expect(legacyApi.submitCreationGeneration).toHaveBeenCalledTimes(1);
    const request = vi.mocked(legacyApi.submitCreationGeneration).mock.calls[0]![0];
    expect(request).toMatchObject({ use: 'image', provider_id: 'books', model_id: 'image-model',
      provider_signature: 'a'.repeat(64), capability_token: 'signed-token', confirmed: true,
      prompt: '生成图书阅读场景', size: '1024x1536', count: 3,
      output: expect.stringMatching(/^D:\/图书成片\/jiuri-image-/) });
    expect(request.output).toMatch(/\.png$/);
    expect(JSON.stringify(request)).not.toContain('models.example');
    expect(legacyApi.getCreationGenerationRequest).toHaveBeenCalledWith('image', request.client_request_id);
    expect(wrapper.get('[data-testid="generation-task"]').text()).toContain('排队中');
  });

  it('视频选择读取 resolution capability，并按 duration 和 reference 提交', async () => {
    const wrapper = render('video_t2v');
    await flushPromises();
    const request = vi.mocked(legacyApi.creationGenerationCapability).mock.calls.at(-1)![0];
    expect(request).toMatchObject({ use: 'video_t2v', provider_id: 'books', model_id: 'video-model' });
    expect(wrapper.get('[data-testid="generation-duration"]').element).toHaveProperty('value', '6');
    await wrapper.get('[data-testid="generation-duration"]').setValue('10');
    await wrapper.get('[data-testid="generation-resolution"]').setValue('1080P');
    await flushPromises();
    await (wrapper.vm as any).$?.exposed?.prepare?.();
    await flushPromises();
    await wrapper.get('[data-testid="generation-confirm"]').trigger('click');
    await wrapper.get('[data-testid="generation-fee-confirmed"]').setValue(true);
    await wrapper.get('[data-testid="generation-confirm"]').trigger('click');
    await flushPromises();
    expect(legacyApi.submitCreationGeneration).toHaveBeenCalledWith(expect.objectContaining({
      use: 'video_t2v', duration: 10, resolution: '1080P', aspect: '16:9',
    }));
  });

  it('提交异常保留请求编号，只查询原请求且不自动重新提交', async () => {
    vi.mocked(legacyApi.submitCreationGeneration).mockRejectedValueOnce(new Error('连接中断'));
    const wrapper = render();
    await flushPromises();
    await (wrapper.vm as any).$?.exposed?.prepare?.();
    await flushPromises();
    await wrapper.get('[data-testid="generation-fee-confirmed"]').setValue(true);
    await wrapper.get('[data-testid="generation-confirm"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="generation-error"]').text()).toContain('连接中断');
    const saved = JSON.parse(localStorage.getItem('jiuri_creation_generation_recovery_v1:http://127.0.0.1:8000')!);
    expect(saved).toMatchObject({ state: 'unknown', use: 'image' });
    expect(legacyApi.submitCreationGeneration).toHaveBeenCalledTimes(1);
  });

  it('参考图须使用文件选择器，并拒绝错误的后缀', async () => {
    vi.mocked(desktopBridge.pickFiles).mockResolvedValueOnce(['D:/书本.mp4']);
    const wrapper = render('video_t2v');
    await flushPromises();
    await wrapper.setProps({ use: 'video_i2v' });
    await flushPromises();
    await wrapper.get('[data-testid="generation-pick-reference"]').trigger('click');
    expect(wrapper.get('[data-testid="generation-error"]').text()).toContain('请选择 PNG 或 JPEG');
    await wrapper.get('[data-testid="generation-reference"]').setValue('D:/首帧.png');
    expect(wrapper.get('[data-testid="generation-reference"]').element).toHaveProperty('value', 'D:/首帧.png');
  });

  it('签名刷新期间保留分辨率选项和选择，并阻止准备', async () => {
    const wrapper = render('video_t2v');
    await flushPromises();
    const pending = deferred<any>();
    vi.mocked(legacyApi.creationGenerationCapability).mockReturnValueOnce(pending.promise);
    await wrapper.get('[data-testid="generation-resolution"]').setValue('1080P');
    expect(wrapper.get('[data-testid="generation-resolution"]').element).toHaveProperty('value', '1080P');
    expect(wrapper.findAll('[data-testid="generation-resolution"] option')).toHaveLength(3);
    await prepare(wrapper);
    expect(wrapper.find('[data-testid="generation-confirmation"]').exists()).toBe(false);
    pending.resolve(capability('video_t2v'));
    await flushPromises();
    await prepare(wrapper);
    expect(wrapper.get('[data-testid="generation-confirmation"]').text()).toContain('1080P');
  });

  it.each(['prompt', 'output', 'use', 'roundtrip'])(
    '能力读取期间 %s 改变就撤销准备', async field => {
      const wrapper = render();
      await flushPromises();
      const pending = deferred<any>();
      vi.mocked(legacyApi.creationGenerationCapability).mockReturnValueOnce(pending.promise);
      const preparing = (wrapper.vm as any).$?.exposed?.prepare?.();
      if (field === 'prompt') await wrapper.setProps({ prompt: '修改后的提示词' });
      if (field === 'use') await wrapper.setProps({ use: 'video_t2v' });
      if (field === 'output') {
        const input = wrapper.get('[data-testid="generation-output"]').element as HTMLInputElement;
        input.value = 'D:/新输出.png';
        input.dispatchEvent(new Event('input', { bubbles: true }));
      }
      if (field === 'roundtrip') {
        await wrapper.setProps({ prompt: '临时修改' });
        await wrapper.setProps({ prompt: '生成图书阅读场景' });
      }
      pending.resolve(capability('image'));
      await preparing;
      await flushPromises();
      expect(wrapper.find('[data-testid="generation-confirmation"]').exists()).toBe(false);
      expect(legacyApi.submitCreationGeneration).not.toHaveBeenCalled();
    });

  it.each(['output', 'resolution'])('读取输出目录期间 %s 更新撤销准备', async field => {
    const wrapper = render('video_t2v');
    await flushPromises();
    await wrapper.setProps({ outputDirectory: '' });
    const pending = deferred<any>();
    vi.mocked(apiClient.getSettings).mockReturnValueOnce(pending.promise);
    const preparing = (wrapper.vm as any).$?.exposed?.prepare?.();
    await flushPromises();
    const input = wrapper.get(`[data-testid="generation-${field}"]`).element as HTMLInputElement | HTMLSelectElement;
    input.value = field === 'output' ? 'D:/新.mp4' : '1080P';
    input.dispatchEvent(new Event(field === 'output' ? 'input' : 'change', { bubbles: true }));
    pending.resolve({ output_dir: 'D:/旧目录' });
    await preparing;
    await flushPromises();
    expect(wrapper.find('[data-testid="generation-confirmation"]').exists()).toBe(false);
    expect(legacyApi.submitCreationGeneration).not.toHaveBeenCalled();
  });

  it('过期能力在确认时阻止 POST', async () => {
    vi.spyOn(Date, 'now').mockReturnValue(1000000);
    vi.mocked(legacyApi.creationGenerationCapability).mockResolvedValue({ ...capability('image'), expires_at: 1001 } as any);
    const wrapper = render();
    await flushPromises();
    await prepare(wrapper);
    vi.mocked(Date.now).mockReturnValue(1001000);
    await confirm(wrapper);
    expect(legacyApi.submitCreationGeneration).not.toHaveBeenCalled();
    expect(wrapper.get('[data-testid="generation-error"]').text()).toContain('过期');
  });

  it('存储写入失败阻止 POST 并保留草稿', async () => {
    const wrapper = render();
    await flushPromises();
    await prepare(wrapper);
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('quota'); });
    await confirm(wrapper);
    expect(legacyApi.submitCreationGeneration).not.toHaveBeenCalled();
    expect(wrapper.text()).toContain('恢复记录无法保存');
    expect(wrapper.find('[data-testid="generation-confirmation"]').exists()).toBe(true);
  });

  it.each([['image', 'E_CREATION_SIGNATURE', 409], ['chat', 'E_CREATION_VALIDATION', 422]] as const)(
    '%s 明确校验失败解锁草稿', async (use, code, status) => {
      if (use === 'chat') vi.mocked(legacyApi.creationGenerationChat).mockRejectedValueOnce(new ApiError('请重新确认', status, code));
      else vi.mocked(legacyApi.submitCreationGeneration).mockRejectedValueOnce(new ApiError('请重新确认', status, code));
      const wrapper = render(use);
      await flushPromises();
      await prepare(wrapper);
      await confirm(wrapper);
      expect(localStorage.getItem(storageKey)).toBeNull();
      expect(wrapper.find('[data-testid="generation-task"]').exists()).toBe(false);
      expect(wrapper.get('[data-testid="generation-model"]').attributes('disabled')).toBeUndefined();
      await prepare(wrapper);
      expect(wrapper.get('[data-testid="generation-fee-confirmed"]').element).toHaveProperty('checked', false);
    });

  it('单次 chat 使用独立端点并展示模型回执', async () => {
    const wrapper = render('chat');
    await flushPromises();
    await prepare(wrapper);
    await confirm(wrapper);
    expect(legacyApi.creationGenerationChat).toHaveBeenCalledWith(expect.objectContaining({
      use: 'chat', client_request_id: expect.stringMatching(/^creation_/), max_tokens: 2048,
    }));
    expect(legacyApi.submitCreationGeneration).not.toHaveBeenCalled();
    expect(wrapper.get('[data-testid="generation-reply"]').text()).toContain('一次性对话结果');
  });

  it('unknown chat 刷新后仅 GET 原 ID，存储仅含恢复字段', async () => {
    vi.mocked(legacyApi.creationGenerationChat).mockRejectedValueOnce(new Error('连接中断'));
    const wrapper = render('chat');
    await flushPromises();
    await prepare(wrapper);
    await confirm(wrapper);
    const saved = JSON.parse(localStorage.getItem(storageKey)!);
    expect(Object.keys(saved).sort()).toEqual(['client_request_id', 'job_id', 'state', 'use']);
    wrapper.unmount();
    wrappers.splice(wrappers.indexOf(wrapper), 1);
    const restored = render('chat');
    await flushPromises();
    expect(legacyApi.getCreationGenerationRequest).toHaveBeenCalledWith('chat', saved.client_request_id);
    await restored.get('[data-testid="generation-recover"]').trigger('click');
    await flushPromises();
    await prepare(restored);
    expect(legacyApi.creationGenerationChat).toHaveBeenCalledTimes(1);
    expect(restored.emitted('busy')?.some(event => event[0] === true)).toBe(true);
  });

  it.each(['request', 'job', 'module', 'inner-request'])(
    '拒绝 %s 不匹配的恢复响应', async field => {
      localStorage.setItem(storageKey, JSON.stringify({ use: 'image', client_request_id: 'original', job_id: 'image-job-1', state: 'unknown' }));
      const result = readback('image', 'original', 'done');
      if (field === 'request') result.client_request_id = 'other';
      if (field === 'job') result.job_id = 'other';
      if (field === 'module') result.job.module_id = 'video_gen';
      if (field === 'inner-request') result.job.client_request_id = 'other';
      vi.mocked(legacyApi.getCreationGenerationRequest).mockResolvedValueOnce(result);
      const wrapper = render();
      await flushPromises();
      expect(wrapper.get('[data-testid="generation-error"]').text()).toMatch(/不匹配/);
      expect(wrapper.find('[data-testid="generation-preview-0"]').exists()).toBe(false);
      expect(JSON.parse(localStorage.getItem(storageKey)!).state).toBe('unknown');
      expect(legacyApi.getJob).not.toHaveBeenCalled();
    });

  it('后台迟到提交保留原 ID，恢复可见时仅 GET', async () => {
    const wrapper = render();
    await flushPromises();
    await prepare(wrapper);
    const pending = deferred<any>();
    vi.mocked(legacyApi.submitCreationGeneration).mockReturnValueOnce(pending.promise);
    await confirm(wrapper);
    const requestId = JSON.parse(localStorage.getItem(storageKey)!).client_request_id;
    await wrapper.setProps({ active: false });
    pending.resolve({ job_id: 'image-job-1', duplicate: false });
    await flushPromises();
    expect(wrapper.emitted('submitted')).toBeUndefined();
    expect(JSON.parse(localStorage.getItem(storageKey)!).state).toBe('unknown');
    await wrapper.setProps({ active: true });
    await flushPromises();
    expect(legacyApi.getCreationGenerationRequest).toHaveBeenCalledWith('image', requestId);
    expect(legacyApi.submitCreationGeneration).toHaveBeenCalledTimes(1);
  });

  it.each(['inactive', 'unmount', 'hidden'] as const)('严格媒体预览在 %s 释放 blob', async mode => {
    localStorage.setItem(storageKey, JSON.stringify({ use: 'image', client_request_id: 'original', job_id: 'image-job-1', state: 'unknown' }));
    vi.mocked(legacyApi.getCreationGenerationRequest).mockImplementation(async (use, requestId) => readback(use, requestId, 'done'));
    const wrapper = render();
    await flushPromises();
    await wrapper.get('[data-testid="generation-preview-0"]').trigger('click');
    await flushPromises();
    const source = 'http://127.0.0.1:8000/api/v1/image/jobs/image-job-1/media/0';
    expect(apiClient.getAuthenticatedBlobUrl).toHaveBeenCalledWith(source, { strict: true });
    expect(wrapper.get('[data-testid="generation-image-preview"]').attributes('src')).toMatch(/^blob:/);
    if (mode === 'inactive') await wrapper.setProps({ active: false });
    if (mode === 'hidden') {
      Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' });
      document.dispatchEvent(new Event('visibilitychange'));
      await nextTick();
    }
    if (mode === 'unmount') { wrapper.unmount(); wrappers.splice(wrappers.indexOf(wrapper), 1); }
    expect(apiClient.revokeBlobUrl).toHaveBeenCalledWith(source);
  });
});
