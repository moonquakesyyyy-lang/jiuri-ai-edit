import { describe, expect, it, vi, beforeEach } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import LocalOpsView from '@/views/LocalOpsView.vue';
import { localOpsApi } from '@/services/local-ops-api';
import { useAppStore } from '@/stores/app-state';

describe('LocalOpsView', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.restoreAllMocks();
  });

  it('展示真实总览、缺费用诚实显示未知、任务取消需二次确认且右侧助手只读诊断', async () => {
    vi.spyOn(localOpsApi, 'getOverview').mockResolvedValue({
      scope: 'single-user-local',
      generated_at: '2026-11-22T07:50:00Z',
      runtime: { app_version: '2.5.1', api_version: 'v1', db_schema_version: 24, db_ok: true },
      tasks: { total: 4, queued: 1, running: 1, cancelling: 0, succeeded: 1, failed: 0, cancelled: 0, interrupted: 1 },
      pending: { confirmations: 0, unknown_submissions: 1 },
      models: {
        total_providers: 1,
        configured_uses: 1,
        unconfigured_uses: 1,
        uses: [
          { use: 'chat', label: '对话', configured: true, provider_name: '本地中转', model_id: 'gpt-6.2', protocol: 'openai', gap_reason: null },
          { use: 'image', label: '文生图', configured: false, provider_name: null, model_id: null, protocol: null, gap_reason: '未分配模型' },
        ],
      },
      usage: {
        ledger_available: false,
        total_cost_cny: null,
        total_tokens: null,
        note: '当前本机账本无真实计费字段，已显示为未知。',
      },
    });
    vi.spyOn(localOpsApi, 'getTasks').mockResolvedValue({
      total: 1,
      items: [
        {
          task_id: 'T-run-1',
          client_request_id: 'req-1',
          type: 'mix',
          state: 'running',
          stage: 'render',
          progress: 0.4,
          message: '正在渲染',
          duration_ms: 1500,
          created_at: '2026-11-22T07:49:00Z',
          started_at: '2026-11-22T07:49:01Z',
          finished_at: null,
          error_code: null,
          error_message: null,
          can_cancel: true,
        },
      ],
    });
    vi.spyOn(localOpsApi, 'getAudit').mockResolvedValue({
      total: 1,
      events: [
        {
          id: 'ev-1',
          source: 'tasks',
          event_type: 'task_created',
          session_id: 'S-1',
          ref_id: 'T-run-1',
          summary: '发起混剪任务',
          usage_tokens: null,
          cost_cny: null,
          created_at: '2026-11-22T07:49:00Z',
        },
      ],
      usage_note: '无真实费用字段时标为未知。',
    });
    const cancelSpy = vi.spyOn(localOpsApi, 'cancelTask').mockResolvedValue();

    const wrapper = mount(LocalOpsView);
    await flushPromises();

    // 总览诚实显示未知费用，并标明单机本机边界
    expect(wrapper.get('[data-testid="ops-scope-badge"]').text()).toContain('单机本机模式');
    expect(wrapper.get('[data-testid="ops-metric-active"]').text()).toContain('2');
    expect(wrapper.get('[data-testid="ops-metric-usage"]').text()).toContain('未知');
    expect(wrapper.get('[data-testid="ops-readonly-assistant"]').text()).toContain('1 条状态未知提交');
    expect(wrapper.get('[data-testid="ops-readonly-assistant"]').text()).toContain('1 个因服务重启中断的任务');
    expect(wrapper.get('[data-testid="ops-boundary-note"]').text()).toContain('托管团队版');

    // 切到任务队列：点取消需二次确认才调用 cancelTask
    await wrapper.get('[data-testid="ops-tab-tasks"]').trigger('click');
    await wrapper.get('[data-testid="ops-cancel-trigger-T-run-1"]').trigger('click');
    expect(cancelSpy).toHaveBeenCalledTimes(0);
    await wrapper.get('[data-testid="ops-cancel-confirm-T-run-1"]').trigger('click');
    await flushPromises();
    expect(cancelSpy).toHaveBeenCalledWith('T-run-1');

    // 切到模型与通道并点击跳设置
    await wrapper.get('[data-testid="ops-tab-models"]').trigger('click');
    expect(wrapper.get('[data-testid="ops-model-row-chat"]').text()).toContain('已配置');
    expect(wrapper.get('[data-testid="ops-model-row-image"]').text()).toContain('未分配模型');

    await wrapper.get('[data-testid="ops-open-settings"]').trigger('click');
    expect(useAppStore().currentView).toBe('settings');
  });
});
