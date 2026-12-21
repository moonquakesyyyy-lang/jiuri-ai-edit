// @vitest-environment happy-dom
/**
 * 10/30 小白验收回归：失败必须让人看见（P0-2/P0-3、P1-1、P1-2）。
 *  - 会话建不起来时：「读取素材」「发送」不能静默返回，必须有提示和「重试」；
 *  - 发送失败时保留用户输入；
 *  - 「接口不存在」类错误翻译成人话，原始信息留在 detail。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import AgentChatView from '../views/AgentChatView.vue';
import { agentSessionApi } from '../services/agent-session-api';
import { ApiError, humanizeApiError, MISSING_FEATURE_MESSAGE } from '../services/api-client';

vi.mock('../stores/app-state', () => ({ useAppStore: () => ({ addToast: vi.fn() }) }));

function button(wrapper: ReturnType<typeof mount>, text: string) {
  const result = wrapper.findAll('button').find((item) => item.text().includes(text));
  if (!result) throw new Error(`Missing button: ${text}`);
  return result;
}

describe('humanizeApiError', () => {
  it('405 / 兜底路由 404 翻译成人话，原始信息进 detail', () => {
    const a = humanizeApiError(new ApiError('Method Not Allowed', 405));
    expect(a.message).toBe(MISSING_FEATURE_MESSAGE);
    expect(a.code).toBe('E_FEATURE_MISSING');
    expect(a.detail).toContain('Method Not Allowed');
    const b = humanizeApiError(new ApiError('资源不存在: api/v1/agent/selection/agent', 404, 'E_NOT_FOUND'));
    expect(b.message).toBe(MISSING_FEATURE_MESSAGE);
    expect(b.detail).toContain('api/v1/agent/selection/agent');
  });

  it('业务 404 原样保留', () => {
    const err = new ApiError('任务不存在', 404, 'TASK_NOT_FOUND');
    expect(humanizeApiError(err)).toBe(err);
  });
});

describe('Agent 对话：没有会话时不能静默', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    // 旧后端缺 agent_session_api：选择接口 404
    vi.spyOn(agentSessionApi, 'getSelection').mockRejectedValue(
      new ApiError(MISSING_FEATURE_MESSAGE, 404, 'E_FEATURE_MISSING', '资源不存在: api/v1/agent/selection/agent'));
    vi.spyOn(agentSessionApi, 'createSession');
    vi.spyOn(agentSessionApi, 'postMessage');
    vi.spyOn(agentSessionApi, 'callTool');
    vi.stubGlobal('fetch', vi.fn().mockImplementation(() => new Promise(() => {})));
  });
  afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); localStorage.clear(); });

  it('进入页面建会话失败：显示原因和「重试建立会话」', async () => {
    const wrapper = mount(AgentChatView);
    await flushPromises();
    expect(wrapper.text()).toContain('会话没有建立成功');
    expect(wrapper.text()).toContain(MISSING_FEATURE_MESSAGE);
    expect(button(wrapper, '重试建立会话').exists()).toBe(true);
    wrapper.unmount();
  });

  it('点「读取素材」会先尝试建会话，失败给提示，不调工具', async () => {
    const wrapper = mount(AgentChatView);
    await flushPromises();
    vi.mocked(agentSessionApi.getSelection).mockClear();
    await button(wrapper, '读取素材').trigger('click');
    await flushPromises();
    expect(agentSessionApi.getSelection).toHaveBeenCalledTimes(1);
    expect(agentSessionApi.callTool).not.toHaveBeenCalled();
    expect(wrapper.find('.error-bar').text()).toContain(MISSING_FEATURE_MESSAGE);
    wrapper.unmount();
  });

  it('点「发送」失败时保留输入内容', async () => {
    const wrapper = mount(AgentChatView);
    await flushPromises();
    const textarea = wrapper.find('textarea');
    await textarea.setValue('做成竖屏 20 秒');
    await button(wrapper, '发送').trigger('click');
    await flushPromises();
    expect((textarea.element as HTMLTextAreaElement).value).toBe('做成竖屏 20 秒');
    expect(agentSessionApi.postMessage).not.toHaveBeenCalled();
    expect(wrapper.find('.error-bar').exists()).toBe(true);
    wrapper.unmount();
  });
});
