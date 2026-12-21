/**
 * 模型配置与状态呈现（T1–T5）回归测试。
 *
 * 覆盖三块：
 * 1. 纯函数：四态推导、错误码文案、URL 脱敏、探测结果视图、候选来源合并。
 * 2. 工作台视图：`__custom__` 伪选项不得残留、取消回原选项、切换失败回服务端真值。
 * 3. 标题栏：版本号只来自 `__JIURI_BOOTSTRAP__.appVersion`，拿不到就是占位。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createPinia, setActivePinia } from 'pinia';
import { mount, flushPromises } from '@vue/test-utils';
import {
  deriveModelState,
  describeProbeCode,
  describeProbeResult,
  mergeModelSuggestions,
  redactUrl,
  sameEndpoint,
} from '../services/legacy-api';
import type { AgentStatus, ModelProfile, ModelsListResponse, ModelTestResponse } from '../types/api';

vi.mock('@/services/legacy-api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/services/legacy-api')>();
  return {
    ...actual,
    legacyApi: {
      ...actual.legacyApi,
      modelsList: vi.fn(),
      modelSave: vi.fn(),
      modelActivate: vi.fn(),
      modelTest: vi.fn(),
      aiModels: vi.fn(),
      // 新增：用表单草稿直连服务商拉列表。默认返回空，让用例走原来的档案路径。
      aiModelsProbe: vi.fn(async () => ({ models: [], error: null })),
      listPlans: vi.fn(async () => ({ plans: [] })),
      listAgentTasks: vi.fn(async () => ({ tasks: [] })),
      agentRuntimeStatus: vi.fn(async () => ({})),
      legacyStatusRaw: vi.fn(async () => ({})),
    },
  };
});

import { legacyApi } from '../services/legacy-api';
import { apiClient } from '../services/api-client';
import AgentWorkbenchView from '../views/AgentWorkbenchView.vue';
import { useAgentStore } from '../stores/agent-store';
import TitleBar from '../components/common/TitleBar.vue';

function profile(over: Partial<ModelProfile> = {}): ModelProfile {
  return {
    name: 'A',
    provider: 'custom',
    base_url: 'https://a.example.com/v1',
    api_path: '/chat/completions',
    model: 'm-a',
    has_key: true,
    key_masked: 'sk-...abcd',
    needs_key: true,
    ...over,
  };
}

function snapshot(over: Partial<ModelsListResponse> = {}): ModelsListResponse {
  return {
    ok: true,
    attached: true,
    profiles: [profile({ name: 'A' }), profile({ name: 'B', base_url: 'https://b.example.com/v1' })],
    active: 'B',
    roles: { storyboard: 'B', chat: 'B', image: '生图' },
    role_labels: { storyboard: '分镜', chat: '对话', image: '生图' },
    presets: [
      { id: 'deepseek', label: 'DeepSeek', base_url: 'https://api.deepseek.com/v1', model: 'deepseek-chat', api_path: '/chat/completions' },
    ],
    ...over,
  };
}

beforeEach(() => {
  setActivePinia(createPinia());
  vi.mocked(legacyApi.modelsList).mockResolvedValue(snapshot());
  vi.mocked(legacyApi.modelSave).mockResolvedValue(snapshot());
  vi.mocked(legacyApi.modelActivate).mockResolvedValue(snapshot());
  vi.mocked(legacyApi.aiModels).mockResolvedValue({ models: [], profile: '' });
});

afterEach(() => {
  vi.clearAllMocks();
  delete window.__JIURI_BOOTSTRAP__;
});

// ---------------------------------------------------------------- 纯函数

describe('四态推导：有密钥 ≠ 能用', () => {
  it('从未测试但有密钥 → 已配置（未验证），不是已就绪', () => {
    const state = deriveModelState(profile());
    expect(state.state).toBe('configured');
    expect(state.label).toBe('已配置（未验证）');
    expect(state.tone).toBe('warn');
  });

  it('后端 tested=true → 已测试；tested=false → 测试失败', () => {
    expect(deriveModelState(profile({ tested: true, tested_at: '2026-10-27T08:00:00Z' })).state).toBe('tested');
    expect(deriveModelState(profile({ tested: false })).state).toBe('failed');
  });

  it('test_evidence.code 失败优先于历史成功', () => {
    const state = deriveModelState(
      profile({ tested: true, test_evidence: { code: 'E_NON_JSON' } })
    );
    expect(state.state).toBe('failed');
    expect(state.hint).toContain('服务返回网页而非 API JSON');
  });

  it('needs_key=false 的本地模型不标缺密钥，算已配置', () => {
    const local = profile({ has_key: false, needs_key: false, provider: 'ollama' });
    const state = deriveModelState(local);
    expect(state.missingKey).toBe(false);
    expect(state.state).toBe('configured');
  });

  it('需要密钥却没有 → 未测试 + 缺密钥', () => {
    const state = deriveModelState(profile({ has_key: false, needs_key: true }));
    expect(state.state).toBe('untested');
    expect(state.missingKey).toBe(true);
  });

  it('本地一次性成功状态可以顶替后端结论', () => {
    const state = deriveModelState(profile(), { tested: true, code: 'ok', tested_at: '2026-10-27T09:00:00Z' });
    expect(state.state).toBe('tested');
  });

  it('档案指纹不匹配的陈旧状态被忽略', () => {
    const p = profile();
    const state = deriveModelState(p, { tested: true, code: 'ok', signature: 'https://old.example.com|/chat/completions|m-old|1' });
    expect(state.state).toBe('configured');
  });

  it('invalidated 立即回到未测试（保存/改地址/改模型/改密钥）', () => {
    const p = profile({ tested: true });
    const state = deriveModelState(p, { invalidated: true });
    expect(state.state).toBe('untested');
    expect(state.hint).toContain('需要重新测试');
  });
});

describe('错误码文案', () => {
  it('E_NON_JSON 明确指出「服务返回网页而非 API JSON」', () => {
    expect(describeProbeCode('E_NON_JSON').title).toBe('服务返回网页而非 API JSON');
  });

  it('E_NOT_FOUND 提示可能缺 /v1 前缀', () => {
    expect(describeProbeCode('E_NOT_FOUND').hint).toContain('/v1');
  });

  it('未知 code 不吞掉原始码', () => {
    expect(describeProbeCode('E_WHATEVER').title).toContain('E_WHATEVER');
  });
});

describe('探测结果视图', () => {
  const failure: ModelTestResponse = {
    ok: false,
    code: 'E_NOT_FOUND',
    message: '404 全部候选失败',
    http_status: 404,
    request_url: 'https://x.ailzd.com/v1/chat/completions?api_key=sk-secret',
    content_type: 'text/html',
    request_id: 'req_1',
    attempts: [
      { url: 'https://x.ailzd.com/chat/completions?key=sk-secret', http_status: 404, content_type: 'text/html', verdict: 'not_found' },
      { url: 'https://x.ailzd.com/v1/chat/completions?token=sk-secret', http_status: 404, content_type: 'text/html', verdict: 'not_found' },
    ],
  };

  it('逐条候选被渲染，且 URL 里的密钥被去掉', () => {
    const view = describeProbeResult(failure);
    expect(view.attempts).toHaveLength(2);
    expect(view.attempts[0].url).toBe('https://x.ailzd.com/chat/completions');
    expect(view.attempts[1].url).toBe('https://x.ailzd.com/v1/chat/completions');
    expect(view.requestUrl).not.toContain('sk-secret');
    expect(view.httpStatus).toBe(404);
    expect(view.contentType).toBe('text/html');
    expect(view.requestId).toBe('req_1');
  });

  it('E_NOT_FOUND 附带最后尝试 URL 与 /v1 提示', () => {
    const view = describeProbeResult(failure);
    expect(view.hint).toContain('https://x.ailzd.com/v1/chat/completions');
    expect(view.hint).toContain('/v1');
  });

  it('E_NON_JSON 展示 Content-Type 与后端原话', () => {
    const view = describeProbeResult({
      ok: false,
      code: 'E_NON_JSON',
      message: '服务返回网页而非 API JSON（HTTP 200，Content-Type: text/html）',
      http_status: 200,
      content_type: 'text/html',
      request_url: 'https://x.ailzd.com/chat/completions',
    });
    expect(view.title).toBe('服务返回网页而非 API JSON');
    expect(view.hint).toContain('text/html');
    expect(view.message).toContain('text/html');
  });

  it('resolved_base_url 被带出来供用户确认', () => {
    const view = describeProbeResult({
      ok: true,
      code: 'ok',
      resolved_base_url: 'https://x.ailzd.com/v1',
      request_url: 'https://x.ailzd.com/v1/chat/completions',
      model: 'deepseek-chat',
      latency_ms: 812,
      attempts: [{ url: 'https://x.ailzd.com/chat/completions', http_status: 404, verdict: 'not_found' }],
    });
    expect(view.tone).toBe('ok');
    expect(view.resolvedBaseUrl).toBe('https://x.ailzd.com/v1');
    expect(view.latencyMs).toBe(812);
  });

  it('缺字段的旧响应不炸', () => {
    const view = describeProbeResult({ ok: false });
    expect(view.code).toBe('E_SDK');
    expect(view.attempts).toEqual([]);
  });
});

describe('URL 脱敏与端点比较', () => {
  it('去掉账号密码与 key/token 查询参数', () => {
    expect(redactUrl('https://user:pass@h.com/v1?api_key=sk-1&x=2&token=sk-2')).toBe(
      'https://h.com/v1?x=2'
    );
  });

  it('尾斜杠与默认端口不算差异', () => {
    expect(sameEndpoint('https://h.com/v1/', 'https://h.com:443/v1')).toBe(true);
    expect(sameEndpoint('https://h.com', 'https://h.com/v1')).toBe(false);
  });
});

describe('模型候选来源', () => {
  it('去重并按 服务商 > 档案 > 预设 保序标注来源', () => {
    const list = mergeModelSuggestions({
      provider: ['p-model'],
      profiles: [profile({ model: 'p-model' }), profile({ model: 'saved-model' })],
      presets: [{ id: 'deepseek', label: 'DeepSeek', model: 'deepseek-chat' }],
    });
    expect(list.map((i) => i.id)).toEqual(['p-model', 'saved-model', 'deepseek-chat']);
    expect(list[0].sourceLabel).toBe('服务商返回');
    expect(list[1].sourceLabel).toBe('已保存档案');
    expect(list[2].sourceLabel).toBe('本地预设');
  });
});

// ---------------------------------------------------------------- 视图行为

describe('工作台：模型选择（T2）', () => {
  async function mountView() {
    const pinia = createPinia();
    setActivePinia(pinia);
    const wrapper = mount(AgentWorkbenchView, { global: { plugins: [pinia] } });
    await flushPromises();
    return wrapper;
  }

  it('初始选中项取服务端 active，而不是第一个档案', async () => {
    const wrapper = await mountView();
    const select = wrapper.find('#agent-model-select').element as HTMLSelectElement;
    expect(select.value).toBe('B');
    wrapper.unmount();
  });

  it('选 __custom__ 后不留伪选项，取消后回到原选项', async () => {
    const wrapper = await mountView();
    const select = wrapper.find('#agent-model-select');
    await select.setValue('__custom__');
    await flushPromises();
    expect((select.element as HTMLSelectElement).value).toBe('B');
    expect(wrapper.find('.dialog').exists()).toBe(true);

    // 关闭对话框（标题栏 X）→ 取消不产生副作用，选中项仍是原档案
    await wrapper.find('.dialog-head .icon-btn').trigger('click');
    await flushPromises();
    expect(wrapper.find('.dialog').exists()).toBe(false);
    expect((wrapper.find('#agent-model-select').element as HTMLSelectElement).value).toBe('B');
    expect(legacyApi.modelSave).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it('切换失败回到服务端真实选中项，而不是首个档案', async () => {
    vi.mocked(legacyApi.modelActivate).mockRejectedValueOnce(new Error('后端拒绝'));
    const wrapper = await mountView();
    await wrapper.find('#agent-model-select').setValue('A');
    await flushPromises();
    expect((wrapper.find('#agent-model-select').element as HTMLSelectElement).value).toBe('B');
    expect(legacyApi.modelsList).toHaveBeenCalledTimes(2);
    wrapper.unmount();
  });

  it('下拉框切换已存在档案只调 activate，不调 save（save 对已存在档案会 409）', async () => {
    vi.mocked(legacyApi.modelActivate).mockResolvedValueOnce(snapshot({ active: 'A' }));
    const wrapper = await mountView();
    await wrapper.find('#agent-model-select').setValue('A');
    await flushPromises();
    expect(legacyApi.modelActivate).toHaveBeenCalledWith({ name: 'A' });
    expect(legacyApi.modelSave).not.toHaveBeenCalled();
    // 来回切
    vi.mocked(legacyApi.modelActivate).mockResolvedValueOnce(snapshot({ active: 'B' }));
    await wrapper.find('#agent-model-select').setValue('B');
    await flushPromises();
    expect((wrapper.find('#agent-model-select').element as HTMLSelectElement).value).toBe('B');
    expect(legacyApi.modelSave).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it('生成方案失败时工作台显示错误和下一步按钮', async () => {
    const wrapper = await mountView();
    const agentStore = useAgentStore();
    agentStore.status = 'error';
    agentStore.errorMessage = '未配置 AI Key：请到「设置 → AI 模型」填写（当前提供方：DeepSeek）';
    await flushPromises();
    const bar = wrapper.find('.plan-error');
    expect(bar.exists()).toBe(true);
    expect(bar.text()).toContain('未配置 AI Key');
    expect(bar.text()).toContain('配置模型');
    expect(bar.text()).toContain('重试');
    wrapper.unmount();
  });

  it('切换成功展示受影响角色，未变的角色明确不动', async () => {
    vi.mocked(legacyApi.modelActivate).mockResolvedValueOnce(
      snapshot({ active: 'A', roles: { storyboard: 'A', chat: 'A', image: '生图' } })
    );
    const wrapper = await mountView();
    await wrapper.find('#agent-model-select').setValue('A');
    await flushPromises();
    expect((wrapper.find('#agent-model-select').element as HTMLSelectElement).value).toBe('A');
    const impact = wrapper.find('.role-impact').text();
    expect(impact).toContain('分镜');
    expect(impact).toContain('保持不动');
    expect(impact).toContain('生图');
    wrapper.unmount();
  });

  it('编辑已有档案保存时必须带 overwrite，否则被后端 409 挡住', async () => {
    // 后端对「同名档案 + 未带 overwrite」返回 409（防止「新建 A」静默换掉「原来的 A」）。
    // 编辑场景用户就是要改这条，前端必须显式 overwrite=true，否则整个编辑流是死的。
    const wrapper = await mountView();
    const editBtn = wrapper.findAll('button').find((b) => b.text().includes('编辑'));
    expect(editBtn, '应有「编辑」按钮').toBeTruthy();
    await editBtn!.trigger('click');
    await flushPromises();
    expect(wrapper.find('.dialog').exists()).toBe(true);

    const saveBtn = wrapper.findAll('.dialog button').find((b) => b.text().includes('保存并启用'));
    expect(saveBtn, '应有「保存并启用」按钮').toBeTruthy();
    await saveBtn!.trigger('click');
    await flushPromises();

    expect(legacyApi.modelSave).toHaveBeenCalledTimes(1);
    const payload = vi.mocked(legacyApi.modelSave).mock.calls[0][0];
    expect(payload.overwrite).toBe(true);
    expect(payload.name).toBe('B');
    wrapper.unmount();
  });

  it('四态徽标不把「有密钥」显示成「已就绪」', async () => {
    const wrapper = await mountView();
    const badge = wrapper.find('.model-state');
    expect(badge.exists()).toBe(true);
    expect(badge.text()).toContain('已配置（未验证）');
    expect(wrapper.text()).not.toContain('已就绪');
    wrapper.unmount();
  });

  it('needs_key=false 的本地模型不显示缺密钥', async () => {
    vi.mocked(legacyApi.modelsList).mockResolvedValue(
      snapshot({
        profiles: [profile({ name: '本地 Ollama', has_key: false, needs_key: false, provider: 'ollama' })],
        active: '本地 Ollama',
        roles: {},
      })
    );
    const wrapper = await mountView();
    expect(wrapper.find('.model-warn').exists()).toBe(false);
    expect(wrapper.find('.model-state').text()).toContain('已配置（未验证）');
    wrapper.unmount();
  });
});

describe('工作台：失败诊断与规范地址确认（T3）', () => {
  async function mountAndEdit(over: Partial<ModelsListResponse> = {}) {
    vi.mocked(legacyApi.modelsList).mockResolvedValue(snapshot(over));
    const pinia = createPinia();
    setActivePinia(pinia);
    const wrapper = mount(AgentWorkbenchView, { global: { plugins: [pinia] } });
    await flushPromises();
    await wrapper.find('.model-bar-right .ghost-btn').trigger('click');
    await flushPromises();
    return wrapper;
  }

  it('E_NON_JSON 展示中文标题、code、Content-Type 与逐条候选', async () => {
    const wrapper = await mountAndEdit();
    vi.mocked(legacyApi.modelTest).mockResolvedValueOnce({
      ok: false,
      code: 'E_NON_JSON',
      message: '服务返回网页而非 API JSON（HTTP 200，Content-Type: text/html）',
      http_status: 200,
      content_type: 'text/html',
      request_url: 'https://b.example.com/chat/completions?key=sk-leak',
      request_id: 'req_x',
      attempts: [
        { url: 'https://b.example.com/chat/completions?key=sk-leak', http_status: 200, content_type: 'text/html', verdict: 'html' },
        { url: 'https://b.example.com/v1/chat/completions?key=sk-leak', http_status: 200, content_type: 'text/html', verdict: 'html' },
      ],
    });

    await wrapper.find('.dialog-foot .ghost-btn').trigger('click');
    await flushPromises();

    const panel = wrapper.find('.probe-panel');
    expect(panel.exists()).toBe(true);
    expect(panel.classes()).toContain('tone-bad');
    expect(panel.find('.probe-title').text()).toBe('服务返回网页而非 API JSON');
    expect(panel.find('.probe-code').text()).toBe('E_NON_JSON');
    expect(panel.text()).toContain('text/html');
    expect(panel.text()).toContain('req_x');
    expect(panel.findAll('.probe-attempts li')).toHaveLength(2);
    // 密钥不进 DOM
    expect(wrapper.html()).not.toContain('sk-leak');
    wrapper.unmount();
  });

  it('E_NOT_FOUND 附带最后尝试地址并提示 /v1', async () => {
    const wrapper = await mountAndEdit();
    vi.mocked(legacyApi.modelTest).mockResolvedValueOnce({
      ok: false,
      code: 'E_NOT_FOUND',
      http_status: 404,
      request_url: 'https://b.example.com/chat/completions',
      attempts: [
        { url: 'https://b.example.com/chat/completions', http_status: 404, verdict: 'not_found' },
      ],
    });
    await wrapper.find('.dialog-foot .ghost-btn').trigger('click');
    await flushPromises();
    const text = wrapper.find('.probe-panel').text();
    expect(text).toContain('https://b.example.com/chat/completions');
    expect(text).toContain('/v1');
    wrapper.unmount();
  });

  it('探测命中的规范地址只给确认条，采用后也不自动保存', async () => {
    const wrapper = await mountAndEdit({
      profiles: [
        profile({ name: 'A' }),
        profile({ name: 'B', base_url: 'https://b.example.com' }),
      ],
    });
    vi.mocked(legacyApi.modelTest).mockResolvedValueOnce({
      ok: true,
      code: 'ok',
      resolved_base_url: 'https://b.example.com/v1',
      request_url: 'https://b.example.com/v1/chat/completions',
      model: 'm-b',
      latency_ms: 812,
      attempts: [
        { url: 'https://b.example.com/chat/completions', http_status: 404, verdict: 'not_found' },
        { url: 'https://b.example.com/v1/chat/completions', http_status: 200, verdict: 'ok' },
      ],
    });

    await wrapper.find('.dialog-foot .ghost-btn').trigger('click');
    await flushPromises();

    const confirmBar = wrapper.find('.probe-confirm');
    expect(confirmBar.exists()).toBe(true);
    expect(confirmBar.text()).toContain('https://b.example.com/v1');
    expect(confirmBar.text()).toContain('不会自动保存');
    expect(legacyApi.modelSave).not.toHaveBeenCalled();

    await confirmBar.findAll('button')[0].trigger('click');
    await flushPromises();
    const baseUrlInput = wrapper.find('input[placeholder="https://api.deepseek.com/v1"]');
    expect((baseUrlInput.element as HTMLInputElement).value).toBe('https://b.example.com/v1');
    expect(wrapper.find('.probe-confirm').exists()).toBe(false);
    expect(legacyApi.modelSave).not.toHaveBeenCalled();
    wrapper.unmount();
  });
});

describe('工作台：保存后回到未测试（T1）', () => {
  it('已测试的档案被保存后立刻变成未测试', async () => {
    vi.mocked(legacyApi.modelsList).mockResolvedValue(
      snapshot({
        profiles: [
          profile({ name: 'A' }),
          profile({ name: 'B', tested: true, tested_at: '2026-10-27T08:00:00Z' }),
        ],
      })
    );
    vi.mocked(legacyApi.modelSave).mockResolvedValue(
      snapshot({
        profiles: [
          profile({ name: 'A' }),
          profile({ name: 'B', tested: true, tested_at: '2026-10-27T08:00:00Z' }),
        ],
      })
    );
    const pinia = createPinia();
    setActivePinia(pinia);
    const wrapper = mount(AgentWorkbenchView, { global: { plugins: [pinia] } });
    await flushPromises();
    expect(wrapper.find('.model-state').text()).toContain('已测试');

    await wrapper.find('.model-bar-right .ghost-btn').trigger('click');
    await flushPromises();
    await wrapper.find('.field-row .field-input').setValue('m-b2');
    await wrapper.find('.dialog-foot .primary-btn').trigger('click');
    await flushPromises();

    expect(legacyApi.modelSave).toHaveBeenCalled();
    expect(wrapper.find('.model-state').text()).toContain('未测试');
    wrapper.unmount();
  });
});

describe('工作台：模型列表可用性（T4）', () => {
  it('搜索框过滤档案，但保留当前选中项', async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const wrapper = mount(AgentWorkbenchView, { global: { plugins: [pinia] } });
    await flushPromises();

    await wrapper.find('.model-search').setValue('A');
    await flushPromises();
    const optionTexts = wrapper.findAll('#agent-model-select option').map((o) => o.text());
    expect(optionTexts.some((t) => t.startsWith('A'))).toBe(true);
    // B 是当前选中项，过滤时不能消失，否则 select 显示空白
    expect(optionTexts.some((t) => t.startsWith('B'))).toBe(true);
    expect(optionTexts).toHaveLength(3); // A + B(当前) + 自定义入口
    wrapper.unmount();
  });

  it('服务商不实现 /models 时给出可手输的兜底文案', async () => {
    vi.mocked(legacyApi.aiModelsProbe).mockResolvedValueOnce({ models: [], error: 'HTTP 404: not found' });
    vi.mocked(legacyApi.aiModels).mockRejectedValueOnce(new Error('404 not found'));
    const pinia = createPinia();
    setActivePinia(pinia);
    const wrapper = mount(AgentWorkbenchView, { global: { plugins: [pinia] } });
    await flushPromises();
    await wrapper.find('.model-bar-right .ghost-btn').trigger('click');
    await flushPromises();
    const pull = wrapper.findAll('.field-row .ghost-btn')[0];
    await pull.trigger('click');
    await flushPromises();
    expect(wrapper.text()).toContain('可手输模型 ID');
    wrapper.unmount();
  });

  it('候选列表标注三种来源', async () => {
    vi.mocked(legacyApi.aiModelsProbe).mockResolvedValueOnce({ models: ['provider-model-1'], error: null });
    const pinia = createPinia();
    setActivePinia(pinia);
    const wrapper = mount(AgentWorkbenchView, { global: { plugins: [pinia] } });
    await flushPromises();
    await wrapper.find('.model-bar-right .ghost-btn').trigger('click');
    await flushPromises();
    await wrapper.findAll('.field-row .ghost-btn')[0].trigger('click');
    await flushPromises();
    const groups = wrapper.findAll('.model-picker optgroup').map((g) => g.attributes('label'));
    expect(groups).toContain('服务商返回');
    expect(groups).toContain('已保存档案');
    expect(groups).toContain('本地预设');
    wrapper.unmount();
  });
});

describe('第 3 轮验收 M3 / P2-9', () => {
  it('新建模型直连失败时不退回默认档案的列表，并显示真实原因', async () => {
    vi.mocked(legacyApi.aiModelsProbe).mockResolvedValueOnce({ models: [], error: 'HTTP 403: Forbidden' });
    vi.mocked(legacyApi.aiModels).mockResolvedValue({ models: ['gpt-4o'], profile: '' });
    const pinia = createPinia();
    setActivePinia(pinia);
    const wrapper = mount(AgentWorkbenchView, { global: { plugins: [pinia] } });
    await flushPromises();
    const add = wrapper.findAll('.model-bar-right .ghost-btn').find((b) => b.text().includes('新增模型'))!;
    await add.trigger('click');
    await flushPromises();
    await wrapper.findAll('.field-row .ghost-btn')[0].trigger('click');
    await flushPromises();
    expect(legacyApi.aiModels).not.toHaveBeenCalled();
    expect(wrapper.text()).toContain('HTTP 403');
    wrapper.unmount();
  });

  it('页头查到原引擎已连接时，模型区立刻重读', async () => {
    vi.mocked(legacyApi.modelsList)
      .mockResolvedValueOnce(snapshot({ ok: false, attached: false, reason: '原引擎启动中', profiles: [] }))
      .mockResolvedValue(snapshot());
    const pinia = createPinia();
    setActivePinia(pinia);
    const wrapper = mount(AgentWorkbenchView, { global: { plugins: [pinia] } });
    await flushPromises();
    expect(wrapper.text()).toContain('原引擎正在启动');

    const { useAppStore } = await import('../stores/app-state');
    useAppStore().legacyStatus = { available: true, status: 'running' } as never;
    await flushPromises();
    expect(wrapper.text()).not.toContain('原引擎正在启动');
    wrapper.unmount();
  });

  it('页头一直是已连接时，每轮复查不再重读（重试上限有效，评审 01M6ATTKR4HE）', async () => {
    vi.useFakeTimers();
    try {
      vi.mocked(legacyApi.modelsList)
        .mockResolvedValue(snapshot({ ok: false, attached: false, reason: '原引擎启动中', profiles: [] }));
      const pinia = createPinia();
      setActivePinia(pinia);
      const { useAppStore } = await import('../stores/app-state');
      const app = useAppStore();
      app.legacyStatus = { available: true, status: 'running' } as never;
      const wrapper = mount(AgentWorkbenchView, { global: { plugins: [pinia] } });
      await flushPromises();
      const before = vi.mocked(legacyApi.modelsList).mock.calls.length;
      // 页头每轮复查都换一个新对象，但 available 一直是 true：不算跳变
      for (let i = 0; i < 5; i += 1) {
        app.legacyStatus = { available: true, status: 'running' } as never;
        await flushPromises();
      }
      expect(vi.mocked(legacyApi.modelsList).mock.calls.length).toBe(before);
      wrapper.unmount();
    } finally {
      vi.useRealTimers();
    }
  });
});

describe('版本不再伪造（api-client 兜底）', () => {
  it('没有 bootstrap 注入时 appVersion 为空串，不回落到硬编码', () => {
    delete window.__JIURI_BOOTSTRAP__;
    expect(apiClient.getBootstrap().appVersion).toBe('');
  });

  it('健康响应缺失或没有版本字段时 app_version 为空串', () => {
    expect(apiClient.normalizeHealth(null).app_version).toBe('');
    expect(apiClient.normalizeHealth({ status: 'ok' }).app_version).toBe('');
  });

  it('后端给了版本就原样透传', () => {
    expect(apiClient.normalizeHealth({ status: 'ok', app: { version: '2.2.2' } }).app_version).toBe('2.2.2');
  });
});

describe('标题栏版本号（T5）', () => {
  function mountBar() {
    const pinia = createPinia();
    setActivePinia(pinia);
    return mount(TitleBar, { global: { plugins: [pinia] } });
  }

  it('使用注入的 appVersion', () => {
    window.__JIURI_BOOTSTRAP__ = {
      apiBaseUrl: 'http://127.0.0.1:8760',
      sessionToken: 't',
      appVersion: '2.2.2',
      desktop: true,
    };
    const wrapper = mountBar();
    expect(wrapper.find('.version-tag').text()).toBe('v2.2.2');
    wrapper.unmount();
  });

  it('没有注入时显示 v— 占位而不是假版本号', () => {
    const wrapper = mountBar();
    const tag = wrapper.find('.version-tag');
    expect(tag.text()).toBe('v—');
    expect(tag.classes()).toContain('placeholder');
    expect(wrapper.html()).not.toContain('v2.0.0 Pro');
    expect(wrapper.html()).not.toContain('v2.0.0');
    wrapper.unmount();
  });

  it('关于面板显示桌面版本、构建标识与引擎版本（含兼容层）', async () => {
    window.__JIURI_BOOTSTRAP__ = {
      apiBaseUrl: 'http://127.0.0.1:8760',
      sessionToken: 't',
      appVersion: '2.2.2',
      buildId: 'r15.20261027',
      desktop: true,
    };
    vi.mocked(legacyApi.legacyStatusRaw).mockResolvedValueOnce({
      sourceVersion: '3.2.19',
      compatLayerVersion: '1.1.0',
    });
    const wrapper = mountBar();
    await wrapper.find('.version-tag').trigger('click');
    await flushPromises();
    const pop = wrapper.find('.about-pop');
    expect(pop.exists()).toBe(true);
    const rows = pop.findAll('.about-row').map((row) => row.text());
    expect(rows).toHaveLength(3);
    expect(rows[0]).toContain('v2.2.2');
    expect(rows[1]).toContain('r15.20261027');
    expect(rows[2]).toContain('3.2.19');
    expect(rows[2]).toContain('1.1.0');
    wrapper.unmount();
  });

  it('构建标识缺失时显示未注入，不编造', async () => {
    window.__JIURI_BOOTSTRAP__ = {
      apiBaseUrl: 'http://127.0.0.1:8760',
      sessionToken: 't',
      appVersion: '2.2.2',
      desktop: true,
    };
    vi.mocked(legacyApi.legacyStatusRaw).mockResolvedValueOnce({
      sourceVersion: '3.2.19',
      compatLayerVersion: '1.1.0',
    });
    const wrapper = mountBar();
    await wrapper.find('.version-tag').trigger('click');
    await flushPromises();
    expect(wrapper.findAll('.about-row')[1].text()).toContain('未注入');
    wrapper.unmount();
  });
});

// ---------------------------------------------------------------- 状态徽标

describe('工作台：Agent 状态徽标', () => {
  async function mountWithStatus(status: AgentStatus) {
    vi.spyOn(apiClient, 'getAgentStatus').mockResolvedValue(status);
    vi.mocked(legacyApi.agentRuntimeStatus).mockResolvedValueOnce({
      enabled: true,
      loading: false,
      sdk_available: true,
    } as never);
    const pinia = createPinia();
    setActivePinia(pinia);
    const wrapper = mount(AgentWorkbenchView, { global: { plugins: [pinia] } });
    await flushPromises();
    return wrapper;
  }

  it('原引擎启动中显示灰色等待，不报故障', async () => {
    const wrapper = await mountWithStatus({
      ready: false,
      configured: false,
      reason: '原引擎启动中',
    } as AgentStatus);
    const chip = wrapper.find('.runtime-status');
    expect(chip.text()).toContain('原引擎启动中');
    expect(chip.classes()).toContain('tone-muted');
    expect(chip.text()).not.toContain('暂时不能生成方案');
    wrapper.unmount();
  });

  it('确认未配置时才用警告口径', async () => {
    const wrapper = await mountWithStatus({
      ready: false,
      configured: false,
      reason: '未配置模型密钥',
    } as AgentStatus);
    const chip = wrapper.find('.runtime-status');
    expect(chip.text()).toContain('暂时不能生成方案');
    expect(chip.classes()).toContain('tone-warn');
    wrapper.unmount();
  });
});
