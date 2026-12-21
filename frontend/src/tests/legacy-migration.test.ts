import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest';
import { createPinia, setActivePinia } from 'pinia';
import { mount, flushPromises } from '@vue/test-utils';
import { legacyApi } from '../services/legacy-api';
import { LegacyJobsStream } from '../services/legacy-jobs-stream';
import ModuleForm from '../components/modules/ModuleForm.vue';
import type { ModuleBrief } from '../types/legacy';

/** 与既有测试一致的 fetch fixture：按 `METHOD pathname` 匹配。 */
function fixture(routes: Record<string, unknown | unknown[]>) {
  const queues = new Map(
    Object.entries(routes).map(([key, value]) => [key, Array.isArray(value) ? [...value] : [value]])
  );
  const calls: Array<{ key: string; body: unknown }> = [];
  const spy = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const key = `${init?.method || 'GET'} ${new URL(String(input)).pathname}`;
    calls.push({ key, body: init?.body ? JSON.parse(String(init.body)) : null });
    const queue = queues.get(key);
    if (!queue?.length) throw new Error(`Unexpected fixture request: ${key}`);
    const body = queue.length > 1 ? queue.shift() : queue[0];
    return new Response(JSON.stringify(body), { status: 200 });
  });
  return { spy, calls };
}

const moduleFixture: ModuleBrief = {
  id: 'split',
  name: '视频分割',
  desc: '按镜头切分视频',
  cat: 'cut',
  icon: '',
  order: 1,
  oneof: '',
  tags: ['切分'],
  group_count: 2,
  field_count: 4,
  groups: [
    {
      title: '输入',
      fields: [
        { key: 'src', label: '源视频', type: 'text', default: '', required: true },
        {
          key: 'mode',
          label: '模式',
          type: 'select',
          default: 'auto',
          options: { auto: '自动', manual: '手动' },
        },
      ],
    },
    {
      title: '高级',
      fields: [
        {
          key: 'threshold',
          label: '阈值',
          type: 'number',
          default: 0.5,
          tier: 'adv',
          widget: 'slider',
          min: 0,
          max: 1,
          step: 0.1,
        },
        { key: 'legacy_flag', label: '旧标记', type: 'bool', default: true, tier: 'hidden' },
      ],
    },
  ],
};

beforeEach(() => {
  setActivePinia(createPinia());
  window.__JIURI_BOOTSTRAP__ = {
    apiBaseUrl: 'http://127.0.0.1:8760',
    sessionToken: 'migration-token',
    desktop: false,
    frontendMode: 'dist',
    appVersion: '2',
  };
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe('legacy 适配层 API 契约', () => {
  it('模块清单与运行打到 /api/v1 下的正确路径', async () => {
    const { calls } = fixture({
      'GET /api/v1/modules': { modules: [], total: 0, categories: {} },
      'POST /api/v1/modules/split/run': { job_id: 'j1', queued: true, module_id: 'split' },
    });

    await legacyApi.listModules();
    const res = await legacyApi.runModule('split', { src: 'D:/a.mp4' });

    expect(res.job_id).toBe('j1');
    expect(calls.map((c) => c.key)).toEqual([
      'GET /api/v1/modules',
      'POST /api/v1/modules/split/run',
    ]);
    expect(calls[1].body).toEqual({ params: { src: 'D:/a.mp4' } });
  });

  it('任务日志带 after 游标，取消走 POST', async () => {
    const { calls } = fixture({
      'GET /api/v1/legacy/jobs/j1/log': { job_id: 'j1', after: 7, next: 9, lines: ['a', 'b'], eof: false },
      'POST /api/v1/legacy/jobs/j1/cancel': { ok: true, job_id: 'j1' },
    });

    const log = await legacyApi.getJobLog('j1', 7);
    expect(log.next).toBe(9);
    expect(log.lines).toEqual(['a', 'b']);

    await legacyApi.cancelJob('j1');
    expect(calls[0].key).toBe('GET /api/v1/legacy/jobs/j1/log');
  });

  it('存储写入携带 expected_revision，路径含中文时正确编码', async () => {
    const { calls } = fixture({
      'PUT /api/v1/stores/%E8%AF%AD%E9%9F%B3%E5%8F%82%E6%95%B0/%E4%B8%BB%E9%9F%B3%E8%89%B2': {
        ok: true,
        versioned: true,
        version: 4,
        conflict: false,
        current_revision: 4,
        server_value: null,
      },
    });

    const res = await legacyApi.storePut('语音参数', '主音色', { rate: 1 }, 3);
    expect(res.version).toBe(4);
    expect(calls[0].body).toEqual({ value: { rate: 1 }, expected_revision: 3 });
  });

  it('任务流地址指向 v1 适配层且不含令牌', () => {
    const url = legacyApi.jobStreamUrl();
    expect(url).toBe('http://127.0.0.1:8760/api/v1/legacy/jobs/stream?interval=1.5');
    expect(url).not.toContain('token');
  });
});

describe('ModuleForm 由 schema 驱动', () => {
  it('core 字段直接渲染，adv 收进更多设置，hidden 不渲染', async () => {
    const wrapper = mount(ModuleForm, { props: { module: moduleFixture } });

    expect(wrapper.text()).toContain('源视频');
    expect(wrapper.text()).toContain('模式');
    expect(wrapper.text()).toContain('更多设置（1 项）');
    // adv 字段在折叠区里：v-show 用 display:none 收起（happy-dom 的 isVisible 不计算布局，直接看内联样式）
    const advGrid = wrapper.find('.adv-grid').element as HTMLElement;
    expect(advGrid.style.display).toBe('none');
    // hidden 字段完全不渲染
    expect(wrapper.text()).not.toContain('旧标记');

    // 展开后可见
    await wrapper.find('.adv-toggle').trigger('click');
    expect((wrapper.find('.adv-grid').element as HTMLElement).style.display).toBe('');
    expect(wrapper.text()).toContain('阈值');
  });

  it('必填为空时拦截提交，不发请求', async () => {
    const { spy } = fixture({});
    const wrapper = mount(ModuleForm, { props: { module: moduleFixture } });

    await wrapper.find('.btn-primary').trigger('click');
    await flushPromises();

    expect(spy).not.toHaveBeenCalled();
    expect(wrapper.find('.error-banner').exists()).toBe(true);
  });

  it('提交时发送全部字段（含 hidden），默认值取自 schema', async () => {
    const { calls } = fixture({
      'POST /api/v1/modules/split/run': { job_id: 'j9', queued: true, module_id: 'split' },
    });
    const wrapper = mount(ModuleForm, { props: { module: moduleFixture } });

    await wrapper.find('input[type="text"]').setValue('D:/素材/a.mp4');
    await wrapper.find('.btn-primary').trigger('click');
    await flushPromises();

    expect(calls).toHaveLength(1);
    expect(calls[0].body).toEqual({
      params: {
        src: 'D:/素材/a.mp4',
        mode: 'auto',
        threshold: 0.5,
        legacy_flag: true,
      },
    });
    expect(wrapper.emitted('submitted')?.[0]).toEqual(['j9']);
  });

  it('恢复默认把已填内容清回 schema 默认值', async () => {
    const wrapper = mount(ModuleForm, { props: { module: moduleFixture } });
    const input = wrapper.find('input[type="text"]');
    await input.setValue('临时路径');
    expect((input.element as HTMLInputElement).value).toBe('临时路径');

    await wrapper.find('.btn-ghost').trigger('click');
    await flushPromises();
    expect((wrapper.find('input[type="text"]').element as HTMLInputElement).value).toBe('');
  });
});

describe('LegacyJobsStream 事件流', () => {
  it('解析 snapshot 帧并把任务列表交给回调', async () => {
    const jobs = [{ id: 'j1', module_id: 'split', state: 'running', status: 'running', progress: 0.4 }];
    const frame = `event: snapshot\ndata: ${JSON.stringify({ jobs })}\n\n`;
    vi.spyOn(globalThis, 'fetch').mockImplementation(async () => {
      const stream = new ReadableStream({
        start(controller) {
          controller.enqueue(new TextEncoder().encode(frame));
          controller.close();
        },
      });
      return new Response(stream, { status: 200 });
    });

    const received: unknown[] = [];
    const modes: string[] = [];
    const stream = new LegacyJobsStream({
      onJobs: (list) => received.push(list),
      onModeChange: (mode) => modes.push(mode),
    });

    stream.start();
    await new Promise((resolve) => setTimeout(resolve, 60));
    stream.stop();

    expect(received).toHaveLength(1);
    expect(received[0]).toEqual(jobs);
    expect(modes).toContain('sse');
  });

  it('连接失败时上报错误并进入重连而不是静默', async () => {
    vi.spyOn(globalThis, 'fetch').mockRejectedValue(new Error('ECONNREFUSED'));

    const errors: string[] = [];
    const stream = new LegacyJobsStream({
      onJobs: () => undefined,
      onError: (message) => errors.push(message),
    });

    stream.start();
    await new Promise((resolve) => setTimeout(resolve, 60));
    stream.stop();

    expect(errors.length).toBeGreaterThan(0);
    expect(errors[0]).toContain('ECONNREFUSED');
  });
});
