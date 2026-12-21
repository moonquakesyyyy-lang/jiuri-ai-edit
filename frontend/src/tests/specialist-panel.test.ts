// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import SpecialistPanel from '../components/agent/SpecialistPanel.vue';
import { useAgentSessionStore } from '../stores/agent-session-store';

const api = vi.hoisted(() => ({
  list: vi.fn(),
  run: vi.fn(),
}));

vi.mock('../services/specialist-api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../services/specialist-api')>();
  return { ...actual, specialistApi: api };
});

function runFixture(overrides: Record<string, unknown> = {}) {
  return {
    subtask_id: 'spec_1', objective: '检查开场与资料证据', roles: ['research', 'script'],
    reports: [
      { role: 'research', label: '资料研究', ok: true, report: {
        summary: '现有证据支持短开场。', findings: [{ point: '先展示问题',
          evidence: '资料提到先展示问题', source_ids: [], severity: 'info' }],
        next_actions: ['补一个开场镜头'], confidence: 'medium', limitations: '' } },
      { role: 'script', label: '脚本策划', ok: false, error: { code: 'E_SPECIALIST_ROLE', message: '脚本模型未返回' } },
    ],
    partial: true, all_failed: false, evidence_digest: 'a'.repeat(64), evidence_stale: false,
    model_calls: 2, failed_roles: ['script'], created_at: '2026-11-15T03:00:00Z', elapsed_ms: 1200,
    ...overrides,
  };
}

function appSnapshot() {
  return {
    session: { session_id: 'S1', workspace: 'agent', state: 'idle', material_root: '',
      output_dir: '', plan_revision: 0, asset_manifest_revision: 0, last_run_id: '' },
    manifest: { revision: 0, assets: [], errors: [] }, plan: null, pending_confirmations: [],
    tools: [], active_run_id: '', events_seq: 0, project_busy: false,
  } as any;
}

async function setup() {
  const store = useAgentSessionStore();
  store.sessionId = 'S1';
  store.snapshot = appSnapshot();
  store.refresh = vi.fn().mockResolvedValue(undefined);
  store.backfill = vi.fn().mockResolvedValue(undefined);
  const wrapper = mount(SpecialistPanel);
  const details = wrapper.get('[data-testid="specialist-panel"]').element as HTMLDetailsElement;
  details.open = true;
  await flushPromises();
  return { wrapper, store };
}

beforeEach(() => {
  setActivePinia(createPinia());
  api.list.mockResolvedValue([]);
  api.run.mockReset();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('专业子任务协作', () => {
  it('读取已有专家分析并显示角色结果', async () => {
    api.list.mockResolvedValue([runFixture()]);
    const { wrapper } = await setup();
    expect(api.list).toHaveBeenCalledWith('S1');
    expect(wrapper.get('[data-testid="specialist-panel"]').text()).toContain('检查开场与资料证据');
    expect(wrapper.get('[data-testid="specialist-panel"]').text()).toContain('先展示问题');
    expect(wrapper.get('[data-testid="specialist-panel"]').text()).toContain('脚本模型未返回');
  });

  it('确认计费前不允许运行，开始后提交角色和目标', async () => {
    const { wrapper } = await setup();
    await wrapper.get('[data-testid="specialist-objective"]').setValue('检查开场');
    expect(wrapper.get('[data-testid="specialist-run"]').attributes('disabled')).toBeDefined();
    await wrapper.get('[data-testid="specialist-confirm-cost"]').setValue(true);
    expect(wrapper.get('[data-testid="specialist-run"]').attributes('disabled')).toBeUndefined();
    api.run.mockResolvedValue(runFixture({ partial: false, failed_roles: [], reports: [
      { role: 'research', label: '资料研究', ok: true, report: {
        summary: '可以开始。', findings: [{ point: '证据足够', evidence: '有来源',
          source_ids: [], severity: 'info' }], next_actions: [], confidence: 'high', limitations: '' } },
    ] }));
    await wrapper.get('[data-testid="specialist-run"]').trigger('click');
    await flushPromises();
    expect(api.run).toHaveBeenCalledWith('S1', expect.objectContaining({
      roles: ['research', 'script'], objective: '检查开场', confirm_model_calls: true,
    }));
    expect(wrapper.get('[data-testid="specialist-status"]').text()).toContain('已完成');
    expect(wrapper.get('[data-testid="specialist-confirm-cost"]').element as HTMLInputElement).toBeTruthy();
  });

  it('角色可以切换，失败显示错误并保留输入', async () => {
    const { wrapper } = await setup();
    await wrapper.get('[data-testid="specialist-role-material_review"]').trigger('click');
    expect(wrapper.get('[data-testid="specialist-role-material_review"]').classes()).toContain('on');
    await wrapper.get('[data-testid="specialist-objective"]').setValue('检查素材');
    await wrapper.get('[data-testid="specialist-confirm-cost"]').setValue(true);
    api.run.mockRejectedValue(new Error('模型分析失败'));
    await wrapper.get('[data-testid="specialist-run"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="specialist-error"]').text()).toContain('模型分析失败');
    expect(wrapper.get('[data-testid="specialist-objective"]').element as HTMLTextAreaElement).toBeTruthy();
  });

  it('切换会话清空旧分析并读取新会话', async () => {
    api.list.mockResolvedValueOnce([runFixture()]).mockResolvedValueOnce([]);
    const { wrapper, store } = await setup();
    expect(wrapper.text()).toContain('检查开场与资料证据');
    store.sessionId = 'S2';
    store.snapshot = { ...appSnapshot(), session: { ...appSnapshot().session, session_id: 'S2' } };
    await flushPromises();
    expect(api.list).toHaveBeenLastCalledWith('S2');
    expect(wrapper.text()).not.toContain('检查开场与资料证据');
  });
});
