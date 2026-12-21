// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import AgentChatView from '../views/AgentChatView.vue';
import { agentSessionApi, type AgentSessionSnapshot } from '../services/agent-session-api';

vi.mock('../stores/app-state', () => ({ useAppStore: () => ({ addToast: vi.fn() }) }));

const wrappers: VueWrapper[] = [];

function snapshot(): AgentSessionSnapshot {
  return {
    session: {
      session_id: 'S1',
      workspace: 'agent',
      state: 'idle',
      material_root: '',
      output_dir: '',
      plan_revision: 0,
      asset_manifest_revision: 0,
      last_run_id: '',
    },
    manifest: { revision: 0, assets: [], errors: [] },
    plan: null,
    pending_confirmations: [{
      confirmation_id: 'CF1',
      action: 'precut_semantic_analysis',
      type: 'semantic_analysis',
      args: {
        review_id: 'R1',
        subtitle_revision: 2,
        estimate: {
          text_chars: 45,
          cue_count: 5,
          request_count: 1,
          price_known: false,
          cost: null,
          currency: 'CNY',
        },
        provider: {
          provider: 'custom',
          profile: 'fixture-chat',
          model: 'fixture-model',
        },
      },
      digest: 'digest',
      state: 'pending',
    }],
    active_run_id: '',
    tools: [],
    events_seq: 0,
  };
}

function render() {
  const wrapper = mount(AgentChatView);
  wrappers.push(wrapper);
  return wrapper;
}

function cancelButton(wrapper: VueWrapper) {
  return wrapper.get('[data-testid="execution-confirmation"]')
    .findAll('button')
    .find(button => button.text() === '取消')!;
}

beforeEach(() => {
  localStorage.clear();
  setActivePinia(createPinia());
  vi.spyOn(agentSessionApi, 'getSelection').mockResolvedValue({ session_id: 'S1', revision: 1 });
  vi.spyOn(agentSessionApi, 'getSession').mockResolvedValue(snapshot());
  vi.spyOn(agentSessionApi, 'listMessages').mockResolvedValue({ messages: [] });
  vi.spyOn(agentSessionApi, 'listEvents').mockResolvedValue({ events: [], latest_seq: 0 });
  vi.spyOn(agentSessionApi, 'eventStreamUrl').mockReturnValue('/stream');
  vi.spyOn(agentSessionApi, 'authHeaders').mockReturnValue({});
  vi.spyOn(agentSessionApi, 'decide').mockResolvedValue({ ok: true });
  vi.spyOn(agentSessionApi, 'callTool');
  vi.stubGlobal('fetch', vi.fn().mockImplementation(() => new Promise(() => {})));
});

afterEach(() => {
  wrappers.splice(0).forEach(wrapper => wrapper.unmount());
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  localStorage.clear();
});

describe('语义精剪费用确认', () => {
  it('初始禁用确认，勾选费用授权后携带 cost_confirmed 批准', async () => {
    const decide = vi.mocked(agentSessionApi.decide);
    const wrapper = render();
    await flushPromises();

    const card = wrapper.get('[data-testid="execution-confirmation"]');
    const approve = card.get('[data-testid="confirm-execution"]');
    expect(approve.attributes('disabled')).toBeDefined();
    expect(decide).not.toHaveBeenCalled();

    await card.get('[data-testid="semantic-confirm-fee-CF1"]').setValue(true);
    expect(approve.attributes('disabled')).toBeUndefined();
    await approve.trigger('click');
    await flushPromises();

    expect(decide).toHaveBeenCalledTimes(1);
    expect(decide).toHaveBeenCalledWith('S1', 'CF1', 'approve', 'digest', true);
  });

  it('取消语义分析时 cost_confirmed 为 false', async () => {
    const decide = vi.mocked(agentSessionApi.decide);
    const wrapper = render();
    await flushPromises();

    await cancelButton(wrapper).trigger('click');
    await flushPromises();

    expect(decide).toHaveBeenCalledTimes(1);
    expect(decide).toHaveBeenCalledWith('S1', 'CF1', 'reject', 'digest', false);
  });
});
