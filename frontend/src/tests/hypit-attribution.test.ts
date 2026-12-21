// @vitest-environment happy-dom
/**
 * 许可证第 1(c) 条红线：Hypit 的名称/LOGO/版权信息在**任何面向用户的界面**上
 * 都不得删改。这里锁两处入口：
 * - 标题栏「关于」弹窗（全局入口）
 * - 爆款复刻页「关于 Hypit」+ 出片报告（见 hypit-wizard.test.ts）
 *
 * 附带锁一条 P5 的收尾修复：任务中心详情页对 `hypit_replicate` 不能显示「未知任务」。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import TitleBar from '../components/common/TitleBar.vue';
import TaskDetailView from '../components/tasks/TaskDetailView.vue';
import HypitAttribution from '../components/replicate/hypit/HypitAttribution.vue';
import { HYPIT_ATTRIBUTION } from '../components/replicate/hypit/constants';
import { useTaskStore } from '../stores/task-store';

describe('Hypit 署名（许可证 1(c) 红线）', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.spyOn(globalThis, 'fetch').mockRejectedValue(new Error('offline in test'));
  });
  afterEach(() => vi.restoreAllMocks());

  it('署名组件原样展示名称 / 版本 / 版权，不提供隐藏开关', () => {
    const wrapper = mount(HypitAttribution);
    const text = wrapper.text();
    expect(text).toContain(HYPIT_ATTRIBUTION.name);
    expect(text).toContain(`v${HYPIT_ATTRIBUTION.cliVersion}`);
    expect(text).toContain('© 2026 Hypit.AI');
    expect(text).toContain('1(c)');
    // 组件不接受「隐藏署名」这类开关（props 只有 compact）
    expect(Object.keys(wrapper.props())).toEqual(['compact']);
  });

  it('标题栏「关于」弹窗里有 Hypit 署名与版权', async () => {
    const wrapper = mount(TitleBar);
    await flushPromises();

    // 弹窗默认收起
    expect(wrapper.find('.about-pop').exists()).toBe(false);

    await wrapper.get('.version-tag').trigger('click');
    await flushPromises();

    const pop = wrapper.get('.about-pop');
    expect(pop.text()).toContain('桌面版本');
    const attribution = pop.get('[data-testid="hypit-attribution"]');
    expect(attribution.text()).toContain('Hypit');
    expect(attribution.text()).toContain('© 2026 Hypit.AI');
    expect(attribution.text()).toContain('本片由 Hypit');

    wrapper.unmount();
  });
});

describe('任务中心：hypit_replicate 不能被显示成「未知任务」', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.spyOn(globalThis, 'fetch').mockRejectedValue(new Error('offline in test'));
  });
  afterEach(() => vi.restoreAllMocks());

  it('详情页类型标签显示「爆款复刻（Hypit）」', async () => {
    const taskStore = useTaskStore();
    taskStore.taskMap = {
      'hypit-task-1': {
        task_id: 'hypit-task-1',
        client_request_id: 'hypit_1',
        type: 'hypit_replicate',
        state: 'running',
        stage: 'hypit-observe',
        progress: 60,
        seq: 3,
        output_dir: 'D:\\输出',
        result: null,
        error: null,
        created_at: new Date().toISOString(),
        updated_at: new Date().toISOString(),
      },
    };
    taskStore.activeTaskId = 'hypit-task-1';

    const wrapper = mount(TaskDetailView);
    await flushPromises();

    const tag = wrapper.get('.type-tag').text();
    expect(tag).toContain('爆款复刻（Hypit）');
    expect(tag).not.toContain('未知任务');

    wrapper.unmount();
  });
});
