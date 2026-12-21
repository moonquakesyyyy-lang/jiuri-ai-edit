// @vitest-environment happy-dom
/**
 * 长任务等待提示：规划/出片原本只有转圈和日志，看不出已经等了多久。
 * 目标不是装饰，而是让「还在跑」与「卡住了」可区分；任务结束必须停表并收起。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { mount } from '@vue/test-utils';
import { nextTick } from 'vue';
import { createPinia, setActivePinia } from 'pinia';
import AgentPlanViewer from '../components/agent/AgentPlanViewer.vue';
import { useAgentStore } from '../stores/agent-store';

describe('Agent 长任务等待提示', () => {
  beforeEach(() => setActivePinia(createPinia()));
  afterEach(() => vi.useRealTimers());

  it('规划中显示已等待秒数，结束后停表收起', async () => {
    vi.useFakeTimers();
    const store = useAgentStore();
    store.status = 'planning';
    store.statusLog = ['正在检查真实 Agent 凭据并提交规划…'];
    const wrapper = mount(AgentPlanViewer);
    await nextTick();
    expect(wrapper.text()).toContain('正在规划分镜');
    expect(wrapper.text()).not.toContain('已等待');

    await vi.advanceTimersByTimeAsync(3200);
    expect(wrapper.text()).toContain('已等待 3 秒');

    store.status = 'idle';
    await nextTick();
    expect(wrapper.text()).not.toContain('已等待');
    wrapper.unmount();
  });
});
