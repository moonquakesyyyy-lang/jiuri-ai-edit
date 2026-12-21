// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createPinia, setActivePinia } from 'pinia';
import { mount, flushPromises } from '@vue/test-utils';
import { ApiError } from '../services/api-client';
import { agentSessionApi } from '../services/agent-session-api';
import { useAgentSessionStore } from '../stores/agent-session-store';
import AgentChatView from '../views/AgentChatView.vue';

const sid = 'sess_00000000000000';
beforeEach(() => { setActivePinia(createPinia()); });
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

/** 缺失/错误归属的失效选择：GET 409，但 detail 带当前指针和版本，用户可确认清除。 */
function invalidError(current = sid, revision = 3): ApiError {
  return new ApiError('选择失效', 409, 'E_SELECTED_SESSION_INVALID',
    JSON.stringify({ session_id: current, revision }));
}

describe('失效选择恢复', () => {
  it('真实错误格式解析，明确确认前不清除、不读取会话；CAS 保留其他窗口选择', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: { code: 'E_SELECTED_SESSION_INVALID', message: '选择失效', detail: JSON.stringify({ session_id: sid, revision: 3 }) } }), { status: 409, headers: { 'Content-Type': 'application/json' } })));
    let saved = 'newer';
    // 另一个窗口在此期间把选择换成了 newer，版本从 3 前进到 4
    let revision = 4;
    const clear = vi.spyOn(agentSessionApi, 'clearSelection').mockImplementation(async (_ws, expected) => {
      if (expected !== revision) {
        throw new ApiError('选择已被更新', 409, 'E_SELECTION_CONFLICT',
          JSON.stringify({ session_id: saved, revision }));
      }
      saved = ''; revision += 1;
      return { session_id: '', revision };
    });
    const get = vi.spyOn(agentSessionApi, 'getSession');
    const create = vi.spyOn(agentSessionApi, 'createSession');
    const wrapper = mount(AgentChatView);
    await flushPromises();
    expect(wrapper.text()).toContain('保存的会话不存在或不属于当前工作区');
    expect(clear).not.toHaveBeenCalled(); expect(get).not.toHaveBeenCalled(); expect(create).not.toHaveBeenCalled();
    const button = (text: string) => wrapper.findAll('button').find(b => b.text().includes(text))!;
    await button('重新开始').trigger('click');
    expect(clear).not.toHaveBeenCalled();
    // 手上是版本 3，对方已经到版本 4：CAS 必须失败，且不能抹掉 newer
    await button('确认清除会话选择').trigger('click'); await flushPromises();
    expect(clear).toHaveBeenCalledWith('agent', 3);
    expect(saved).toBe('newer');
    wrapper.unmount();
  });

  it('版本仍有效时确认清除成功，且不读取也不删除历史会话', async () => {
    let revision = 3;
    let saved = sid;
    vi.spyOn(agentSessionApi, 'getSelection').mockRejectedValue(invalidError(sid, 3));
    const clear = vi.spyOn(agentSessionApi, 'clearSelection').mockImplementation(async (_ws, expected) => {
      if (expected !== revision) throw new ApiError('冲突', 409, 'E_SELECTION_CONFLICT', '{}');
      saved = ''; revision += 1;
      return { session_id: '', revision };
    });
    const get = vi.spyOn(agentSessionApi, 'getSession');
    const store = useAgentSessionStore();
    await expect(store.ensureSession()).rejects.toThrow();
    expect(store.invalidSelection).toBe(sid);
    await store.reset();
    expect(clear).toHaveBeenCalledWith('agent', 3);
    expect(saved).toBe('');
    expect(get).not.toHaveBeenCalled();
  });

  it('网络错误和其他 409 不能伪装为失效选择', async () => {
    for (const err of [new ApiError('断线', 0, 'NETWORK_ERROR'), new ApiError('冲突', 409, 'OTHER', JSON.stringify({ session_id: sid, revision: 3 }))]) {
      setActivePinia(createPinia());
      vi.spyOn(agentSessionApi, 'getSelection').mockRejectedValue(err);
      const store = useAgentSessionStore();
      await expect(store.ensureSession()).rejects.toThrow();
      expect(store.invalidSelection).toBeNull(); expect(store.sessionId).toBe('');
      vi.restoreAllMocks();
    }
  });

  it('无效错误负载不提供清除依据', async () => {
    for (const detail of ['{}', JSON.stringify({ session_id: sid }), JSON.stringify({ session_id: sid, revision: -1 }), JSON.stringify({ session_id: sid, revision: '3' })]) {
      setActivePinia(createPinia());
      vi.restoreAllMocks();
      vi.spyOn(agentSessionApi, 'getSelection')
        .mockRejectedValue(new ApiError('错误', 409, 'E_SELECTED_SESSION_INVALID', detail));
      const store = useAgentSessionStore();
      await expect(store.ensureSession()).rejects.toThrow();
      expect(store.invalidSelection).toBeNull();
    }
  });
});
