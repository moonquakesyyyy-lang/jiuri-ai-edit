import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createPinia, setActivePinia } from 'pinia';
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils';
import { apiClient } from '../services/api-client';
import { legacyApi } from '../services/legacy-api';
import { useVideoGenerationStore } from '../stores/video-generation-store';
import ToolsView from '../views/ToolsView.vue';

const base = 'http://127.0.0.1:8760';
const storageKey = `jiuri_image_request_v1:${base}`;
const signature = 'a'.repeat(64);
const nextSignature = 'b'.repeat(64);
const requestId = 'image-request-original';
const storedRequest = { client_request_id: requestId, provider_signature: signature, jobId: 'image_job_1' };
const output = 'D:/output/book.png';
const media = '/api/v1/image/jobs/image_job_1/media/0';
const capability = { ready: true, provider: 'fixture', model: 'image-model', profile: 'image-profile',
  provider_signature: signature, idempotent_submission: true, sizes: ['1024x1024', '1280x720'],
  count_min: 1, count_max: 8 };
const payload = { prompt: '书本封面', size: '1024x1024', out: output, count: 1 as const,
  client_request_id: requestId, provider_signature: signature };
const doneJob = { job_id: 'image_job_1', state: 'done', progress: 100,
  outputs: [output], media_urls: [media] };
const wrappers: VueWrapper[] = [];
type Call = { path: string; method: string; init?: RequestInit };
type Handler = (call: Call) => Response | Promise<Response> | undefined;
let calls: Call[];

function json(value: unknown, status = 200) {
  return new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } });
}

function mockServer(handler?: Handler) {
  return vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const path = new URL(String(input)).pathname;
    const call = { path, method: init?.method || 'GET', init };
    calls.push(call);
    const custom = handler?.(call);
    if (custom) return await custom;
    if (path === '/api/v1/image/capability') return json(capability);
    if (path === '/api/v1/settings') return json({ output_dir: 'D:/output' });
    if (path === '/api/v1/image/jobs' && call.method === 'POST') return json({ job_id: 'image_job_1' });
    if (path === '/api/v1/image/jobs/image_job_1') return json(doneJob);
    if (path === `/api/v1/image/requests/${requestId}`) {
      return json({ client_request_id: requestId, state: 'known', job_id: 'image_job_1', job: doneJob });
    }
    throw new Error(`Unexpected request: ${call.method} ${path}`);
  });
}

async function imageView(props: { initialPrompt?: string; initialImageSize?: string } = {}) {
  const view = mount(ToolsView, { props: { imageOnly: true, ...props } });
  wrappers.push(view);
  await flushPromises();
  return view;
}

async function fill(view: VueWrapper) {
  await view.get('[data-testid="image-prompt"]').setValue(payload.prompt);
  await view.get('[data-testid="image-output"]').setValue(output);
  await view.get('[data-testid="image-fee-confirm"]').setValue(true);
}

async function submit(view: VueWrapper) {
  await fill(view);
  await view.get('[data-testid="image-submit"]').trigger('click');
  await flushPromises();
}

function seed(jobId = '') {
  sessionStorage.setItem(storageKey, JSON.stringify({ ...storedRequest, jobId }));
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  setActivePinia(createPinia());
  vi.useFakeTimers();
  apiClient.setMockEnabled(false);
  window.__JIURI_BOOTSTRAP__ = { apiBaseUrl: base, sessionToken: 'fixture-token', desktop: false,
    frontendMode: 'dist', appVersion: 'test' };
  vi.spyOn(crypto, 'randomUUID').mockReturnValue(requestId as `${string}-${string}-${string}-${string}-${string}`);
  calls = [];
});

afterEach(() => {
  wrappers.splice(0).forEach(view => view.unmount());
  apiClient.clearAuthenticatedBlobCache();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe('image generation tool async integration', () => {
  it('loads signed capability in image-only mode and keeps the video target from switching tabs', async () => {
    mockServer();
    useVideoGenerationStore().jobId = 'existing_video';
    const view = await imageView({ initialPrompt: '初始封面', initialImageSize: '1280x720' });
    expect(calls.map(call => call.path)).toEqual(['/api/v1/image/capability', '/api/v1/settings']);
    expect(view.find('[role="tablist"]').exists()).toBe(false);
    expect(view.get('[data-testid="image-capability"]').text()).toContain('image-model');
    expect((view.get('[data-testid="image-size"]').element as HTMLSelectElement).value).toBe('1280x720');
    expect((view.get('[data-testid="image-prompt"]').element as HTMLTextAreaElement).value).toBe('初始封面');
    expect((view.get('[data-testid="image-output"]').element as HTMLInputElement).value)
      .toBe(`D:/output/image_${requestId}.png`);
    expect(view.get('[data-testid="image-submit"]').attributes('disabled')).toBeDefined();
  });

  it('seeds props or exposed drafts only when the prompt editor is empty', async () => {
    mockServer();
    const view = await imageView({ initialPrompt: '已有草稿' });
    await view.setProps({ initialPrompt: '新传入提示', initialImageSize: '1280x720' });
    const exposed = view.vm as unknown as { prepareImageDraft: (prompt: string, size: string) => void };
    exposed.prepareImageDraft('方法传入提示', '1280x720');
    expect((view.get('[data-testid="image-prompt"]').element as HTMLTextAreaElement).value).toBe('已有草稿');
    expect((view.get('[data-testid="image-size"]').element as HTMLSelectElement).value).toBe('1024x1024');
    await view.get('[data-testid="image-prompt"]').setValue('');
    exposed.prepareImageDraft('方法传入提示', '1280x720');
    await flushPromises();
    expect((view.get('[data-testid="image-prompt"]').element as HTMLTextAreaElement).value).toBe('方法传入提示');
    expect((view.get('[data-testid="image-size"]').element as HTMLSelectElement).value).toBe('1280x720');
  });

  it('submits the exact signed payload once with count fixed at one and records before POST', async () => {
    mockServer(call => {
      if (call.method === 'POST') {
        expect(JSON.parse(sessionStorage.getItem(storageKey)!)).toEqual({ ...storedRequest, jobId: '' });
      }
      return undefined;
    });
    const view = await imageView();
    await submit(view);
    const posts = calls.filter(call => call.method === 'POST');
    expect(posts).toHaveLength(1);
    expect(posts[0].path).toBe('/api/v1/image/jobs');
    expect(JSON.parse(String(posts[0].init?.body))).toEqual(payload);
    expect(posts[0].init?.headers).toMatchObject({ Authorization: 'Bearer fixture-token' });
    expect(JSON.parse(sessionStorage.getItem(storageKey)!)).toEqual(storedRequest);
    expect(view.get('[data-testid="image-count"]').attributes('disabled')).toBeDefined();
    expect(view.get('[data-testid="image-count"]').attributes('max')).toBe('1');
    expect(view.get('[data-testid="image-submit"]').attributes('disabled')).toBeDefined();
    await vi.advanceTimersByTimeAsync(1500);
    await flushPromises();
    expect(view.get('[data-testid="image-task"]').text()).toContain('图像生成完成');
    expect(calls.filter(call => call.method === 'POST')).toHaveLength(1);
  });

  it.each([
    { ready: false, reason: '请配置生成图片用途' },
    { provider_signature: '' },
    { idempotent_submission: false },
  ])('blocks submission when signed capability is unavailable: %j', async change => {
    mockServer(call => call.path === '/api/v1/image/capability' ? json({ ...capability, ...change }) : undefined);
    const view = await imageView();
    await fill(view);
    await view.get('[data-testid="image-submit"]').trigger('click');
    expect(calls.some(call => call.method === 'POST')).toBe(false);
  });

  it.each(['image-prompt', 'image-size', 'image-output'])('requires fresh fee confirmation after editing %s', async field => {
    mockServer();
    const view = await imageView();
    await fill(view);
    expect(view.get('[data-testid="image-submit"]').attributes('disabled')).toBeUndefined();
    await view.get(`[data-testid="${field}"]`).setValue(field === 'image-size' ? '1280x720' : 'changed');
    expect((view.get('[data-testid="image-fee-confirm"]').element as HTMLInputElement).checked).toBe(false);
    expect(view.get('[data-testid="image-submit"]').attributes('disabled')).toBeDefined();
  });

  it('handles stale capability 409 by refreshing signature and requiring another explicit confirmation', async () => {
    let capabilityReads = 0;
    mockServer(call => {
      if (call.path === '/api/v1/image/capability') {
        return json({ ...capability, provider_signature: capabilityReads++ ? nextSignature : signature });
      }
      if (call.method === 'POST') return json({ detail: '图片模型档案已改变，请重新核对模型与费用' }, 409);
      return undefined;
    });
    const view = await imageView();
    await submit(view);
    expect(capabilityReads).toBe(2);
    expect(sessionStorage.getItem(storageKey)).toBeNull();
    expect(view.text()).toContain('图片模型档案已改变');
    expect((view.get('[data-testid="image-fee-confirm"]').element as HTMLInputElement).checked).toBe(false);
    expect(view.get('[data-testid="image-submit"]').attributes('disabled')).toBeDefined();
    await vi.advanceTimersByTimeAsync(4500);
    expect(calls.filter(call => call.method === 'POST')).toHaveLength(1);
    await view.get('[data-testid="image-fee-confirm"]').setValue(true);
    await view.get('[data-testid="image-submit"]').trigger('click');
    await flushPromises();
    const posts = calls.filter(call => call.method === 'POST');
    expect(JSON.parse(String(posts[1].init?.body)).provider_signature).toBe(nextSignature);
  });

  it.each(['network', 'server', 'receipt'])('recovers an unknown %s submission with GET only, including after remount', async failure => {
    let requestReads = 0;
    mockServer(call => {
      if (call.method === 'POST') {
        if (failure === 'network') return Promise.reject(new Error('connection lost'));
        return failure === 'server' ? json({ detail: 'upstream error' }, 500) : json({});
      }
      if (call.path.includes('/image/requests/')) {
        requestReads++;
        return requestReads === 1 ? json({ client_request_id: requestId, state: 'unknown' })
          : json({ client_request_id: requestId, state: 'known', job_id: doneJob.job_id, job: doneJob });
      }
      return undefined;
    });
    const first = await imageView();
    await submit(first);
    expect(first.get('[data-testid="image-task"]').text()).toContain('提交结果待确认');
    await first.get('[data-testid="image-recover"]').trigger('click');
    await flushPromises();
    expect(first.get('[data-testid="image-submit"]').attributes('disabled')).toBeDefined();
    first.unmount();
    const restored = await imageView({ initialPrompt: '新草稿' });
    expect(restored.get('[data-testid="image-task"]').text()).toContain('图像生成完成');
    expect((restored.get('[data-testid="image-prompt"]').element as HTMLTextAreaElement).value).toBe('新草稿');
    expect(requestReads).toBe(2);
    expect(calls.filter(call => call.method === 'POST')).toHaveLength(1);
    expect(JSON.parse(sessionStorage.getItem(storageKey)!)).toEqual(storedRequest);
  });

  it('keeps a missing original job locked and offers readback without resubmission', async () => {
    seed();
    mockServer(call => call.path.includes('/image/requests/')
      ? json({ client_request_id: requestId, state: 'missing', job_id: 'image_job_1' }) : undefined);
    const view = await imageView();
    expect(view.get('[data-testid="image-task"]').text()).toContain('历史已清理');
    await vi.advanceTimersByTimeAsync(4500);
    expect(calls.filter(call => call.path.includes('/image/requests/'))).toHaveLength(1);
    expect(view.get('[data-testid="image-submit"]').attributes('disabled')).toBeDefined();
    expect(calls.some(call => call.method === 'POST')).toBe(false);
  });

  it('shows queued, running and failed job states while polling the original job', async () => {
    seed('image_job_1');
    const states = ['queued', 'running', 'failed'];
    mockServer(call => call.path === '/api/v1/image/jobs/image_job_1'
      ? json({ ...doneJob, state: states.shift() || 'failed', outputs: [], media_urls: [],
        error: states.length ? '' : '生成失败详情' }) : undefined);
    const view = await imageView();
    expect(view.text()).toContain('图片任务排队中');
    await vi.advanceTimersByTimeAsync(1500);
    await flushPromises();
    expect(view.text()).toContain('正在生成图像');
    await vi.advanceTimersByTimeAsync(1500);
    await flushPromises();
    expect(view.text()).toContain('生成失败详情');
    const reads = calls.length;
    await vi.advanceTimersByTimeAsync(4500);
    expect(calls).toHaveLength(reads);
    expect(view.find('img').exists()).toBe(false);
  });

  it('stops before POST if the original request cannot be persisted', async () => {
    mockServer();
    const view = await imageView();
    vi.spyOn(sessionStorage, 'setItem').mockImplementation(() => { throw new Error('storage full'); });
    await submit(view);
    expect(view.text()).toContain('原请求保存失败');
    expect(calls.some(call => call.method === 'POST')).toBe(false);
  });

  it('previews a backend-shaped request readback through its authenticated media route, opens and releases the blob', async () => {
    seed();
    const readback = {
      client_request_id: requestId, job_id: 'image_job_1', state: 'known',
      job: {
        id: 'image_job_1', job_id: 'image_job_1', module: 'image_gen', module_id: 'image_gen',
        name: '图片生成', status: 'done', state: 'done', progress: 100, message: '',
        created_at: '2026-11-20T00:00:00+00:00', started_at: '', finished_at: '',
        outputs: [output], result: null, error: '', interrupted: false, log_tail: [],
        client_request_id: requestId, provider_signature: signature,
        media_urls: ['/api/v1/image/jobs/image_job_1/media/0'],
      },
    };
    mockServer(call => {
      if (call.path === `/api/v1/image/requests/${requestId}`) return json(readback);
      if (call.path === '/api/v1/image/jobs/image_job_1/media/0') {
        return new Response(new Blob(['fixture'], { type: 'image/png' }));
      }
      return undefined;
    });
    vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:fixture-image');
    const revoke = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});
    const preview = vi.spyOn(apiClient, 'getAuthenticatedBlobUrl');
    const view = await imageView();
    expect(calls.some(call => call.path === `/api/v1/image/requests/${requestId}`)).toBe(true);
    expect(view.get('[data-testid="image-task"]').text()).toContain('图像生成完成');
    expect(view.find('img').exists()).toBe(false);
    await view.get('[data-testid="image-preview-0"]').trigger('click');
    await flushPromises();
    expect(preview).toHaveBeenCalledWith(readback.job.media_urls[0], { strict: true });
    const mediaCall = calls.find(call => call.path === readback.job.media_urls[0]);
    expect(mediaCall?.method).toBe('GET');
    expect(mediaCall?.init?.headers)
      .toMatchObject({ Authorization: 'Bearer fixture-token' });
    expect(calls.every(call => call.method === 'GET')).toBe(true);
    expect(view.get('img').attributes('src')).toBe('blob:fixture-image');
    expect(view.get('[data-testid="image-open-0"]').attributes())
      .toMatchObject({ href: 'blob:fixture-image', target: '_blank', rel: 'noopener noreferrer' });
    view.unmount();
    expect(revoke).toHaveBeenCalledWith('blob:fixture-image');
  });

  it.each([
    'https://outside.example/api/v1/image/jobs/image_job_1/media/0',
    '/api/v1/image/jobs/other_job/media/0',
    'data:image/png;base64,aGVsbG8=',
    'blob:unexpected-image',
    `${media}?token=leak`,
  ])('rejects an output URL outside the selected authenticated image route: %s', async mediaUrl => {
    seed('image_job_1');
    mockServer(call => call.path === '/api/v1/image/jobs/image_job_1'
      ? json({ ...doneJob, media_urls: [mediaUrl] }) : undefined);
    const preview = vi.spyOn(apiClient, 'getAuthenticatedBlobUrl');
    const view = await imageView();
    await view.get('[data-testid="image-preview-0"]').trigger('click');
    await flushPromises();
    expect(preview).not.toHaveBeenCalled();
    expect(view.find('img').exists()).toBe(false);
    expect(view.find('[data-testid="image-open-0"]').exists()).toBe(false);
    expect(view.get('[role="alert"]').text()).toContain('图片预览地址与当前任务不匹配');
  });

  it('shows preview authentication failure without exposing the protected URL as an image or link', async () => {
    seed('image_job_1');
    mockServer(call => call.path === media ? json({ detail: 'unauthorized' }, 401) : undefined);
    const view = await imageView();
    await view.get('[data-testid="image-preview-0"]').trigger('click');
    await flushPromises();
    expect(view.get('[role="alert"]').text()).toContain('HTTP 401');
    expect(view.find('img').exists()).toBe(false);
    expect(view.find('[data-testid="image-open-0"]').exists()).toBe(false);
  });

  it('encodes image job and request readback identifiers in the API adapter', async () => {
    const request = vi.spyOn(apiClient, 'requestLegacy').mockResolvedValue({});
    await legacyApi.getImageJob('job/a b');
    await legacyApi.getImageRequest('original/a b');
    expect(request.mock.calls.map(call => call[0])).toEqual([
      '/image/jobs/job%2Fa%20b', '/image/requests/original%2Fa%20b',
    ]);
    expect(request.mock.calls.every(call => call.length === 1)).toBe(true);
  });
});
