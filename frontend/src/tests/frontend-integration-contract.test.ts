import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest';
import { createPinia, setActivePinia } from 'pinia';
import { mount, flushPromises } from '@vue/test-utils';
import { apiClient } from '../services/api-client';
import { desktopBridge } from '../services/desktop-bridge';
import { useAgentStore, parentDirectory } from '../stores/agent-store';
import { useAppStore } from '../stores/app-state';
import { useAssetStore } from '../stores/asset-store';
import { createLegacyMessageHandler } from '../services/legacy-message-bridge';
import LegacyWorkbenchView from '../views/LegacyWorkbenchView.vue';
import AgentPlanView from '../views/AgentPlanView.vue';
import SettingsView from '../views/SettingsView.vue';

const plan = { plan_id: 'p1', title: '合同方案', idea: 'test', target_sec: 12, created: '2026-10-25', scenes: [{ idx: 1, sec: 12, visual: '实拍', voiceover: '测试', clip: 'D:\\media\\a.mp4' }] };
function fixture(routes: Record<string, unknown | unknown[]>) {
  const queues = new Map(Object.entries(routes).map(([key, value]) => [key, Array.isArray(value) ? [...value] : [value]]));
  return vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const key = `${init?.method || 'GET'} ${new URL(String(input)).pathname}`;
    const queue = queues.get(key);
    if (!queue?.length) throw new Error(`Unexpected fixture request: ${key}`);
    const body = queue.length > 1 ? queue.shift() : queue[0];
    if (body instanceof Error) throw body;
    if ((body as any)?.httpError) return new Response(JSON.stringify({ detail: (body as any).message }), { status: (body as any).httpError });
    return new Response(JSON.stringify(body), { status: 200 });
  });
}
const base = { 'GET /api/v1/agent/status': { ready: true, configured: true }, 'POST /api/v1/agent/plan': { job_id: 'j1' }, 'GET /api/v1/agent/plans/p1': { plan } };

beforeEach(() => {
  setActivePinia(createPinia());
  vi.useFakeTimers();
  vi.spyOn(desktopBridge, 'isAvailable').mockReturnValue(false);
  window.__JIURI_BOOTSTRAP__ = { apiBaseUrl: 'http://127.0.0.1:8760', sessionToken: 'contract-token', desktop: false, frontendMode: 'dist', appVersion: '2' };
});
afterEach(() => { vi.restoreAllMocks(); vi.useRealTimers(); });

describe('受认证代理真实字段合同 fixtures（无远程模型调用）', () => {
  it.each([true, false])('映射原生 ready=%s，false 不被 available 别名覆盖', async (ready) => {
    fixture({ 'GET /api/v1/legacy/status': { ready, available: true, baseUrl: 'http://127.0.0.1:58123', sourceVersion: 'original', moduleCount: 0, error: ready ? '' : '启动失败' } });
    const info = await apiClient.getLegacyStatus();
    expect(info).toMatchObject({ available: ready, url: 'http://127.0.0.1:58123', version: 'original', module_count: 0 });
    expect(info.status).toBe(ready ? 'running' : 'error');
  });
  it('原生桌面桥 raw 字段同样映射', async () => {
    vi.mocked(desktopBridge.isAvailable).mockReturnValue(true);
    vi.spyOn(desktopBridge, 'getLegacyInfo').mockResolvedValue({ ready: true, baseUrl: 'http://127.0.0.1:58123', sourceVersion: 'old', moduleCount: 17 });
    expect(await apiClient.getLegacyStatus()).toMatchObject({ available: true, module_count: 17, version: 'old' });
  });
  it('无 key 即使健康能力 available=true 也禁止规划', async () => {
    const fetch = fixture({ 'GET /api/v1/agent/status': { ready: true, configured: false, reason: '旧 profile 未配置 key' } });
    const store = useAgentStore();
    useAppStore().health = { capabilities: { agent_plan: { available: true } } } as any;
    store.ideaPrompt = 'test';
    await store.generatePlan();
    expect(store.status).toBe('error');
    expect(store.errorMessage).toContain('旧 profile');
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(store.planResult).toBeNull();
  });
  it('job_id 不代表成功；queued/running 保持处理中，done 后按 result.plan_id 读取旧方案', async () => {
    const fetch = fixture({ ...base, 'GET /api/v1/agent/jobs/j1': [{ id: 'j1', status: 'queued' }, { id: 'j1', status: 'running', log_tail: ['真实日志'] }, { id: 'j1', status: 'done', result: { plan_id: 'p1', scene_count: 1 } }] });
    const store = useAgentStore(); store.ideaPrompt = 'test';
    useAssetStore().assets = [{ path: 'D:\\media\\a.mp4' }] as any;
    const pending = store.generatePlan(); await flushPromises();
    expect(store.status).toBe('planning'); expect(store.planResult).toBeNull();
    await store.generatePlan(); // 禁重入
    await vi.advanceTimersByTimeAsync(1000); expect(store.status).toBe('planning');
    await vi.advanceTimersByTimeAsync(1000); await pending;
    expect(store.status).toBe('finished');
    expect(store.planResult?.scenes[0]).toMatchObject({ index: 1, duration: 12, visual_intent: '实拍', voiceover: '测试' });
    const post = fetch.mock.calls.find(([url]) => String(url).endsWith('/agent/plan'))!;
    expect(JSON.parse(String(post[1]?.body)).video_dir).toBe('D:\\media');
    expect((post[1]?.headers as any).Authorization).toBe('Bearer contract-token');
    expect(fetch.mock.calls.filter(([url]) => String(url).endsWith('/agent/plan'))).toHaveLength(1);
  });
  it.each(['error', 'cancelled'])('规划后台终态 %s 真实显示且不读取计划', async (status) => {
    fixture({ ...base, 'GET /api/v1/agent/jobs/j1': { id: 'j1', status, error: '后台实际原因' } });
    const store = useAgentStore(); store.ideaPrompt = 'test'; await store.generatePlan();
    expect(store.status).toBe(status); expect(store.errorMessage).toBe('后台实际原因'); expect(store.planResult).toBeNull();
  });
  it('执行持续轮询直至 done 并显示真实 outputs', async () => {
    fixture({ 'POST /api/v1/agent/execute': { job_id: 'e1' }, 'GET /api/v1/agent/jobs/e1': [{ id: 'e1', status: 'running' }, { id: 'e1', status: 'done', outputs: ['D:\\out\\real.mp4'] }] });
    const store = useAgentStore(); store.planResult = apiClient.normalizeAgentPlan(plan);
    const pending = store.executeCurrentPlan(); await flushPromises(); expect(store.status).toBe('executing');
    await store.executeCurrentPlan(); await vi.advanceTimersByTimeAsync(1000); await pending;
    expect(store.status).toBe('finished'); expect(store.outputs).toEqual(['D:\\out\\real.mp4']);
  });
  it.each(['error', 'cancelled'])('执行终态 %s 不误报完成', async (status) => {
    fixture({ 'POST /api/v1/agent/execute': { job_id: 'e1' }, 'GET /api/v1/agent/jobs/e1': { id: 'e1', status, error: '渲染实际原因' } });
    const store = useAgentStore(); store.planResult = apiClient.normalizeAgentPlan(plan); await store.executeCurrentPlan();
    expect(store.status).toBe(status); expect(store.errorMessage).toBe('渲染实际原因');
  });
  it('服务失败保留 detail，不浏览器直连 AI 或 Hypit', async () => {
    const fetch = fixture({ 'POST /api/v1/ai/test': { httpError: 503, message: '引擎离线' }, 'GET /api/v1/hypit/status': { httpError: 502, message: 'Hypit失败' }, 'POST /api/v1/hypit/drafts/validate': { httpError: 502, message: '校验失败' } });
    expect(await apiClient.testAIConnection({ base_url: 'https://model.example', model: 'm' })).toMatchObject({ ok: false, status_code: 503, error_message: '引擎离线' });
    await expect(apiClient.getHypitStatus()).rejects.toThrow('Hypit失败');
    await expect(apiClient.validateHypitDraft({ draft_id: 'd', bundle: {} })).rejects.toThrow('校验失败');
    expect(fetch).toHaveBeenCalledTimes(3);
    expect(fetch.mock.calls.every(([url]) => String(url).startsWith('http://127.0.0.1:8760/api/v1/'))).toBe(true);
  });
  it('模型配置显示掩码；保存时未改的密钥不回传，掩码绝不当真值', async () => {
    // 设置页模型配置已换代为渠道中心（ChannelHubPanel）：掩码只展示，
    // 编辑弹窗密钥框留空保存时不回传 api_key，掩码字符串绝不进请求体。
    const state = {
      channels: [{ key: 'model', name: '模型', base_url: 'https://model.example/v1',
                    api_key_set: true, api_key_masked: 'sk-...1234',
                    secret_key_set: false, secret_key_masked: '', headers: {},
                    rate_limit: { rps: null, max_concurrency: null, max_running: null },
                    enabled: true, sort: 10, model_count: 1 }],
      models: [{ key: 'real', channel_key: 'model', upstream_model: 'real', label: 'real',
                 vendor: '', hint: '', tags: [], kind: 'text', protocol: null,
                 capabilities: {}, pricing: { billing: 'token', tiers: [] },
                 enabled: true, sort: 10, status: 'online', enable_issues: [] }],
      plugins: [], assignments: {}, uses: [{ id: 'chat', label: '对话' }],
      runtime: { ready: true },
    };
    const fetch = fixture({
      'GET /api/v1/settings': { output_dir: '', ffmpeg_dir: '', theme: 'dark', llm: {} },
      'GET /api/v1/channel-hub/state': state,
      'PUT /api/v1/channel-hub/channels/model': state,
    });
    const wrapper = mount(SettingsView, { global: { stubs: { HypitPaidStatus: true } } }); await flushPromises();
    expect(wrapper.text()).toContain('sk-...1234');
    await wrapper.get('[data-testid="hub-edit-channel"]').trigger('click'); await flushPromises();
    const keyInput = wrapper.get('[data-testid="channel-apikey-input"]').element as HTMLInputElement;
    expect(keyInput.value).toBe('');
    expect(keyInput.placeholder).toContain('留空保持原密钥不变');
    expect(wrapper.text()).toContain('已配置 sk-...1234');
    await wrapper.get('[data-testid="channel-dialog"] form').trigger('submit'); await flushPromises();
    const call = fetch.mock.calls.find(([url, init]) => String(url).endsWith('/channel-hub/channels/model') && init?.method === 'PUT')!;
    const body = JSON.parse(String(call[1]?.body));
    expect(body).toMatchObject({ name: '模型', base_url: 'https://model.example/v1' });
    expect(body).not.toHaveProperty('api_key');
    expect(String(call[1]?.body)).not.toContain('sk-...1234');
    wrapper.unmount();
  });
  it('显式素材目录优先于素材库首文件', async () => {
    const fetch = fixture({ ...base, 'GET /api/v1/agent/jobs/j1': { id: 'j1', status: 'done', result: { plan_id: 'p1' } } });
    const store = useAgentStore(); store.ideaPrompt = 'test'; store.materialDirectory = 'E:\\明确目录';
    useAssetStore().assets = [{ path: 'D:\\media\\a.mp4' }] as any;
    await store.generatePlan();
    const call = fetch.mock.calls.find(([url]) => String(url).endsWith('/agent/plan'))!;
    expect(JSON.parse(String(call[1]?.body)).video_dir).toBe('E:\\明确目录');
  });
  it('旧任务 interrupted 按中断错误展示', async () => {
    fixture({ ...base, 'GET /api/v1/agent/jobs/j1': { id: 'j1', status: 'interrupted' } });
    const store = useAgentStore(); store.ideaPrompt = 'test'; await store.generatePlan();
    expect(store.status).toBe('error'); expect(store.errorMessage).toContain('中断');
  });
  it('done 缺少 result.plan_id 不误报成功', async () => {
    fixture({ ...base, 'GET /api/v1/agent/jobs/j1': { id: 'j1', status: 'done', result: {} } });
    const store = useAgentStore(); store.ideaPrompt = 'test'; await store.generatePlan();
    expect(store.status).toBe('error'); expect(store.errorMessage).toContain('plan_id');
  });
  it('规划 HTTP 故障真实显示', async () => {
    fixture({ ...base, 'POST /api/v1/agent/plan': { httpError: 503, message: 'Agent服务失败' } });
    const store = useAgentStore(); store.ideaPrompt = 'test'; await store.generatePlan();
    expect(store.status).toBe('error'); expect(store.errorMessage).toBe('Agent服务失败');
  });
  it('轮询超时结束本地等待，不声称后台取消或成功', async () => {
    fixture({ ...base, 'GET /api/v1/agent/jobs/j1': { id: 'j1', status: 'running' } });
    const store = useAgentStore(); store.ideaPrompt = 'test'; const pending = store.generatePlan(); await flushPromises();
    await vi.advanceTimersByTimeAsync(600000); await pending;
    expect(store.status).toBe('error'); expect(store.errorMessage).toContain('后台任务状态尚未确认');
  });
  it('Agent组件卸载停止后续轮询', async () => {
    const fetch = fixture({ ...base, 'GET /api/v1/agent/jobs/j1': { id: 'j1', status: 'running' } });
    const wrapper = mount(AgentPlanView); await flushPromises();
    const store = useAgentStore(); store.ideaPrompt = 'test'; const pending = store.generatePlan(); await flushPromises();
    wrapper.unmount(); await pending; const count = fetch.mock.calls.length;
    await vi.advanceTimersByTimeAsync(10000); expect(fetch).toHaveBeenCalledTimes(count);
    expect(store.status).toBe('error');
  });
  it('显式目录优先，文件父目录支持 Windows/Unix 根目录', () => {
    expect(parentDirectory('C:\\a.mp4')).toBe('C:\\'); expect(parentDirectory('/a.mp4')).toBe('/'); expect(parentDirectory('/media/a.mp4')).toBe('/media');
  });
  it('工作台真实 raw ready 控制 iframe；工作台走会话入口而非裸 origin；地址不含伪 hash；离线错误与重试存在', async () => {
    // 当前文档的 CSP 必须已经放行旧引擎的精确 origin，iframe 才会渲染
    window.__JIURI_BOOTSTRAP__ = { ...window.__JIURI_BOOTSTRAP__!, frameOrigins: ['http://127.0.0.1:58123'] };
    fixture({ 'GET /api/v1/legacy/status': [{ ready: false, error: '启动故障', moduleCount: 0 }, { ready: true, baseUrl: 'http://127.0.0.1:58123', workbenchUrl: 'http://127.0.0.1:58123/api/compat/session?ticket=t1', sessionAuth: true, moduleCount: 2 }] });
    const wrapper = mount(LegacyWorkbenchView); await flushPromises();
    expect(wrapper.find('iframe').exists()).toBe(false); expect(wrapper.text()).toContain('启动故障');
    await vi.advanceTimersByTimeAsync(3000); await flushPromises();
    // 旧页面是裸 fetch：裸 origin 会被 401，必须用兼容层会话入口。
    expect(wrapper.find('iframe').attributes('src')).toBe('http://127.0.0.1:58123/api/compat/session?ticket=t1');
    expect(apiClient.normalizeLegacyStatus({ ready: true, baseUrl: 'http://127.0.0.1:58123' }).workbench_url)
      .toBe('http://127.0.0.1:58123');
    expect(apiClient.normalizeLegacyStatus({ ready: false, baseUrl: 'http://127.0.0.1:58123', workbenchUrl: 'x' }).workbench_url)
      .toBe('');
    wrapper.unmount();
  });
  it('文档 frame 策略未放行旧引擎时不渲染 iframe，只提示刷新且不自动刷新', async () => {
    // 旧引擎换端口后当前文档不会自动放宽：必须由用户确认刷新，不能偷偷 reload
    window.__JIURI_BOOTSTRAP__ = { ...window.__JIURI_BOOTSTRAP__!, frameOrigins: [] };
    fixture({ 'GET /api/v1/legacy/status': { ready: true, baseUrl: 'http://127.0.0.1:58123', workbenchUrl: 'http://127.0.0.1:58123/api/compat/session?ticket=t1', sessionAuth: true, moduleCount: 2 } });
    const reload = vi.fn();
    const original = window.location;
    Object.defineProperty(window, 'location', { configurable: true, value: { ...original, reload } });
    const wrapper = mount(LegacyWorkbenchView); await flushPromises();
    expect(wrapper.find('iframe').exists()).toBe(false);
    expect(wrapper.text()).toContain('刷新并加载工作台');
    expect(reload).not.toHaveBeenCalled();
    await wrapper.find('.frame-policy-notice button').trigger('click');
    expect(reload).toHaveBeenCalledTimes(1);
    Object.defineProperty(window, 'location', { configurable: true, value: original });
    wrapper.unmount();
  });
  it('postMessage 校验精确 origin/source/reqId 并拒绝重复请求，定向回复', async () => {
    vi.mocked(desktopBridge.isAvailable).mockReturnValue(true);
    const pick = vi.spyOn(desktopBridge, 'pickFiles').mockResolvedValue(['D:\\a.mp4']);
    const frame = document.createElement('iframe'); document.body.append(frame);
    const bridge = createLegacyMessageHandler(() => frame, () => 'http://127.0.0.1:58123');
    const source = frame.contentWindow!; const post = vi.spyOn(source, 'postMessage').mockImplementation(() => {});
    const data = { type: 'JIURI_LEGACY_PICK_FILES', reqId: 'request-1' };
    for (const event of [ { origin: 'http://evil.example', source, data }, { origin: 'http://127.0.0.1:58123', source: window, data }, { origin: 'http://127.0.0.1:58123', source, data: { ...data, reqId: '' } } ]) await bridge.handler(event as any);
    expect(pick).not.toHaveBeenCalled();
    const event = { origin: 'http://127.0.0.1:58123', source, data } as any;
    await bridge.handler(event); await bridge.handler(event);
    expect(pick).toHaveBeenCalledTimes(1); expect(post).toHaveBeenCalledWith({ type: 'JIURI_LEGACY_PICK_FILES_RES', reqId: 'request-1', files: ['D:\\a.mp4'] }, 'http://127.0.0.1:58123');
    bridge.dispose(); frame.remove();
  });
});
