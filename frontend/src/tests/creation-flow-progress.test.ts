// @vitest-environment happy-dom
import { describe, expect, it } from 'vitest';
import { mount } from '@vue/test-utils';
import CreationFlowProgress from '../components/agent/CreationFlowProgress.vue';
import type { CreationFlowStep } from '../services/creation-project-api';

describe('creation flow progress', () => {
  it('按服务端完成步骤、当前阶段及下一动作展示进度', () => {
    const steps = [
      { id: 'requirements', label: '创作需求', state: 'complete', detail: '已保存' },
      { id: 'materials', label: '素材检查', state: 'running', detail: '正在核对素材' },
      { id: 'render', label: '制作', state: 'pending', detail: '' },
    ] as CreationFlowStep[];
    const wrapper = mount(CreationFlowProgress, { props: { steps, nextAction: '检查素材' } });
    expect(wrapper.get('[data-testid="flow-progress-count"]').text()).toBe('1 / 3 步已完成');
    expect(wrapper.get('[data-testid="flow-progress-current"]').text()).toContain('素材检查 · 正在核对素材');
    expect(wrapper.get('[data-testid="flow-progress-next"]').text()).toBe('下一步：检查素材');
    expect(wrapper.get('[data-testid="creation-flow-progress"]').attributes('aria-valuemax')).toBe('3');
    expect(wrapper.get('.progress-track span').attributes('style')).toContain('33.333');
  });

  it('全部完成時顯示完整步数且不虚构当前阶段', () => {
    const wrapper = mount(CreationFlowProgress, { props: {
      steps: [{ id: 'done', label: '已完成', state: 'complete', detail: '' }] as CreationFlowStep[], nextAction: '核对结果',
    } });
    expect(wrapper.get('[data-testid="flow-progress-count"]').text()).toBe('1 / 1 步已完成');
    expect(wrapper.find('[data-testid="flow-progress-current"]').exists()).toBe(false);
  });
});
