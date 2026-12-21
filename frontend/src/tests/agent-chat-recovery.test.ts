// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import AgentChatView from '../views/AgentChatView.vue';
import { agentSessionApi, type AgentSessionSnapshot } from '../services/agent-session-api';
import { ApiError } from '../services/api-client';

vi.mock('../stores/app-state', () => ({ useAppStore: () => ({ addToast: vi.fn() }) }));

let saved = 'old';
let revision = 1;
const snapshot: AgentSessionSnapshot = {
  session: { session_id: 'old', workspace: 'agent', state: 'idle', material_root: '', output_dir: '', plan_revision: 0, asset_manifest_revision: 0, last_run_id: '' },
  manifest: { revision: 0, assets: [], errors: [] }, plan: null,
  pending_confirmations: [], active_run_id: '', tools: [], events_seq: 0,
};

/** 假服务端：选择指针带单调 revision，写入必须带匹配的版本（CAS）。 */
function conflict(): ApiError {
  return new ApiError('选择已被更新', 409, 'E_SELECTION_CONFLICT',
    JSON.stringify({ session_id: saved, revision }));
}

function button(wrapper: ReturnType<typeof mount>, text: string) {
  const result = wrapper.findAll('button').find((item) => item.text().includes(text));
  if (!result) throw new Error(`Missing button: ${text}`);
  return result;
}

describe('恢复失败操作', () => {
  beforeEach(() => {
    saved = 'old';
    revision = 1;
    vi.spyOn(agentSessionApi, 'getSelection').mockImplementation(async () => ({ session_id: saved, revision }));
    vi.spyOn(agentSessionApi, 'clearSelection').mockImplementation(async (_ws, expected) => {
      if (expected !== revision) throw conflict();
      saved = ''; revision += 1;
      return { session_id: '', revision };
    });
    setActivePinia(createPinia());
    vi.spyOn(agentSessionApi, 'createSession');
    vi.spyOn(agentSessionApi, 'getSession').mockRejectedValue(new ApiError('请求失败', 404));
    vi.spyOn(agentSessionApi, 'listMessages').mockResolvedValue({ messages: [] });
    vi.spyOn(agentSessionApi, 'listEvents').mockResolvedValue({ events: [], latest_seq: 0 });
    vi.spyOn(agentSessionApi, 'eventStreamUrl').mockReturnValue('/stream');
    vi.spyOn(agentSessionApi, 'authHeaders').mockReturnValue({});
    vi.stubGlobal('fetch', vi.fn().mockImplementation(() => new Promise(() => {})));
  });
  afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); localStorage.clear(); });

  it.each([404, 500, 0])('错误 %s 保留选择，取消清除不会创建或删除会话', async (status) => {
    vi.mocked(agentSessionApi.getSession).mockRejectedValue(new ApiError('请求失败', status));
    const wrapper = mount(AgentChatView);
    await flushPromises();
    expect(wrapper.text()).toContain('会话恢复失败');
    expect(saved).toBe('old');
    await button(wrapper, '重新开始').trigger('click');
    expect(wrapper.text()).toContain('不会删除服务器历史');
    await button(wrapper, '取消').trigger('click');
    expect(saved).toBe('old');
    expect(agentSessionApi.createSession).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it('确认后仅清除本地选择，需另行建立会话', async () => {
    const wrapper = mount(AgentChatView);
    await flushPromises();
    await button(wrapper, '重新开始').trigger('click');
    await button(wrapper, '确认清除会话选择').trigger('click');
    await flushPromises();
    expect(saved).toBe('');
    expect(wrapper.text()).toContain('服务器历史未删除');
    expect(agentSessionApi.createSession).not.toHaveBeenCalled();
    expect(button(wrapper, '建立或恢复会话').exists()).toBe(true);
    wrapper.unmount();
  });

  it('重试成功后恢复同一会话并隐藏操作', async () => {
    const wrapper = mount(AgentChatView);
    await flushPromises();
    vi.mocked(agentSessionApi.getSession).mockResolvedValue(snapshot);
    await button(wrapper, '重试恢复').trigger('click');
    await flushPromises();
    expect(wrapper.text()).not.toContain('会话恢复失败');
    expect(saved).toBe('old');
    expect(agentSessionApi.createSession).not.toHaveBeenCalled();
    wrapper.unmount();
  });
});
