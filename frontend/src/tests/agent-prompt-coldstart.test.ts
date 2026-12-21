/**
 * 冷启动前十几秒还没读到 Agent 状态时，提示卡不能说成「配置故障」。
 * 只有 agentStatus 真正返回后，才显示原因与「检查/配置」入口。
 */
import { beforeEach, describe, expect, it } from 'vitest';
import { createPinia, setActivePinia } from 'pinia';
import { mount } from '@vue/test-utils';
import AgentPromptInput from '../components/agent/AgentPromptInput.vue';
import { useAgentStore } from '../stores/agent-store';
import type { AgentStatus } from '../types/api';

beforeEach(() => {
  setActivePinia(createPinia());
});

describe('配置提示的冷启动状态', () => {
  it('未读到状态时显示「正在确认」，不显示故障结论', () => {
    const wrapper = mount(AgentPromptInput);

    expect(wrapper.text()).toContain('正在确认 Agent 状态');
    expect(wrapper.text()).toContain('原引擎冷启动约需');
    expect(wrapper.text()).not.toContain('暂时不能生成方案');
    expect(wrapper.text()).toContain('等待引擎启动');
    expect(wrapper.text()).not.toContain('需先配置模型');
    expect(wrapper.findAll('button').some((b) => b.text().includes('重新检查'))).toBe(false);

    wrapper.unmount();
  });

  it('后端报「原引擎启动中」时按等待处理，不出现故障标题和入口', () => {
    const store = useAgentStore();
    store.agentStatus = {
      ready: false,
      configured: false,
      reason: '原引擎启动中',
    } as AgentStatus;

    const wrapper = mount(AgentPromptInput);

    expect(wrapper.text()).toContain('原引擎启动中，稍后可生成方案');
    expect(wrapper.text()).not.toContain('暂时不能生成方案');
    expect(wrapper.text()).toContain('等待引擎启动');
    expect(wrapper.text()).not.toContain('需先配置模型');
    expect(wrapper.find('.notice.tone-info').exists()).toBe(true);
    expect(wrapper.find('.notice-actions').exists()).toBe(false);

    wrapper.unmount();
  });

  it('确认不可用后显示原因和两个入口', () => {
    const store = useAgentStore();
    store.agentStatus = {
      ready: false,
      configured: false,
      reason: '未配置模型密钥',
    } as AgentStatus;

    const wrapper = mount(AgentPromptInput);

    expect(wrapper.text()).toContain('Agent 暂时不能生成方案');
    expect(wrapper.text()).toContain('未配置模型密钥');
    expect(wrapper.text()).toContain('需先配置模型');
    const labels = wrapper.findAll('button').map((b) => b.text());
    expect(labels.some((t) => t.includes('重新检查'))).toBe(true);
    expect(labels.some((t) => t.includes('配置模型'))).toBe(true);

    wrapper.unmount();
  });
});
