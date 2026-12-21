// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import AgentRunChanges from '../components/agent/AgentRunChanges.vue';
import type {
  AgentRunChange,
  AgentRunChangesResponse,
  AgentRunChangeUndoResult,
} from '../services/agent-run-changes-api';

const api = vi.hoisted(() => ({
  list: vi.fn(),
  undo: vi.fn(),
}));

vi.mock('@/services/agent-run-changes-api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/services/agent-run-changes-api')>();
  return { ...actual, agentRunChangesApi: api };
});

function change(overrides: Partial<AgentRunChange> = {}): AgentRunChange {
  return {
    change_id: 'chg_plan_2',
    kind: 'plan',
    label: '方案 v1 → v2',
    before_revision: 1,
    after_revision: 2,
    current_revision: 2,
    reversible: true,
    undo_blocked_code: '',
    undo_blocked_reason: '',
    summary: { mode: 'shots', shot_count: 2, before_shot_count: 1, options_changed: ['fps'] },
    evidence: {
      event_seq: 8, event_type: 'plan_diff', run_id: 'run_1',
      tool_call_id: 'tc_1', tool: 'edit_shots',
    },
    ...overrides,
  };
}

function response(changes: AgentRunChange[]): AgentRunChangesResponse {
  return {
    ok: true,
    session_id: 'S1',
    run_id: 'run_1',
    target_revisions: { plan: 2, story_draft: 0, speech_draft: 0 },
    changes,
    undoable_count: changes.filter((item) => item.reversible).length,
  };
}

function undoResult(): AgentRunChangeUndoResult {
  return {
    ok: true,
    session_id: 'S1',
    run_id: 'run_1',
    change_id: 'chg_plan_2',
    kind: 'plan',
    before_revision: 1,
    after_revision: 2,
    restored_revision: 3,
    client_request_id: 'undo_test',
    duplicate: false,
  };
}

async function setup(props: Record<string, unknown> = {}) {
  api.list.mockResolvedValue(response([change()]));
  const wrapper = mount(AgentRunChanges, {
    props: { sessionId: 'S1', runId: 'run_1', ...props },
  });
  await flushPromises();
  return wrapper;
}

beforeEach(() => {
  api.list.mockReset();
  api.undo.mockReset();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('本轮修改与撤销', () => {
  it('按轮次读取并展示修订与证据', async () => {
    const wrapper = await setup();
    expect(api.list).toHaveBeenCalledWith('S1', 'run_1');
    const panel = wrapper.get('[data-testid="agent-run-changes"]');
    expect(panel.text()).toContain('方案 v1 → v2');
    expect(panel.text()).toContain('shots · 2 镜');
    expect(panel.text()).toContain('证据：plan_diff #8');
    expect(panel.text()).toContain('1 / 1 项可撤销');
  });

  it('证据不足时显示原因且按钮不可点', async () => {
    api.list.mockResolvedValue(response([change({
      reversible: false,
      undo_blocked_code: 'E_RUN_CHANGE_SUPERSEDED',
      undo_blocked_reason: '该变更之后已有新方案，请先撤销更晚的变更',
    })]));
    const wrapper = mount(AgentRunChanges, {
      props: { sessionId: 'S1', runId: 'run_1' },
    });
    await flushPromises();
    expect(wrapper.get('[data-testid="run-change-blocked"]').text())
      .toContain('该变更之后已有新方案');
    expect(wrapper.get('[data-testid="run-change-undo"]').attributes('disabled')).toBeDefined();
    await wrapper.get('[data-testid="run-change-undo"]').trigger('click');
    expect(api.undo).not.toHaveBeenCalled();
  });

  it('明确点击后按 CAS 修订号提交，成功后刷新并通知父组件', async () => {
    api.list.mockResolvedValueOnce(response([change()]))
      .mockResolvedValueOnce(response([change({
        reversible: false,
        current_revision: 3,
        undo_blocked_reason: '该变更之后已有新方案，请先撤销更晚的变更',
      })]));
    api.undo.mockResolvedValue(undoResult());
    const wrapper = mount(AgentRunChanges, {
      props: { sessionId: 'S1', runId: 'run_1' },
    });
    await flushPromises();
    await wrapper.get('[data-testid="run-change-undo"]').trigger('click');
    await flushPromises();
    expect(api.undo).toHaveBeenCalledWith(
      'S1', 'run_1', 'chg_plan_2',
      expect.objectContaining({
        expected_revision: 2,
        confirm_undo: true,
        client_request_id: expect.stringMatching(/^undo_/),
      })
    );
    expect(wrapper.emitted('applied')?.[0]?.[0]).toMatchObject({ restored_revision: 3 });
    expect(api.list).toHaveBeenCalledTimes(2);
    expect(wrapper.get('[data-testid="run-change-blocked"]').text())
      .toContain('该变更之后已有新方案');
  });

  it('撤销冲突显示错误并保留列表', async () => {
    const wrapper = await setup();
    api.undo.mockRejectedValue(new Error('方案已有新版本，撤销未执行'));
    await wrapper.get('[data-testid="run-change-undo"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="run-change-error"]').text())
      .toContain('方案已有新版本');
    expect(wrapper.text()).toContain('方案 v1 → v2');
    expect(wrapper.emitted('error')?.[0]?.[0]).toContain('方案已有新版本');
  });

  it('执行中或作品忙碌时全部禁用', async () => {
    const wrapper = await setup({ activeRunId: 'run_1' });
    expect(wrapper.get('[data-testid="run-change-undo"]').attributes('disabled')).toBeDefined();
    expect(wrapper.text()).toContain('仍在执行');
    await wrapper.setProps({ activeRunId: '', projectBusy: true });
    await flushPromises();
    expect(wrapper.get('[data-testid="run-change-undo"]').attributes('disabled')).toBeDefined();
    expect(wrapper.text()).toContain('任务或确认待处理');
  });

  it('切换会话或轮次重新读取，清掉旧列表', async () => {
    const wrapper = await setup();
    api.list.mockResolvedValueOnce(response([]));
    await wrapper.setProps({ sessionId: 'S2', runId: 'run_2' });
    await flushPromises();
    expect(api.list).toHaveBeenLastCalledWith('S2', 'run_2');
    expect(wrapper.text()).not.toContain('方案 v1 → v2');
    expect(wrapper.get('[data-testid="run-change-empty"]').text())
      .toContain('本轮没有可证明归属的修改');
  });
});
