// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import AgentChatView from '../views/AgentChatView.vue';
import { agentSessionApi, type AgentConfirmation, type AgentEvent, type AgentSessionSnapshot } from '../services/agent-session-api';
import { useAgentSessionStore } from '../stores/agent-session-store';

vi.mock('../stores/app-state', () => ({ useAppStore: () => ({ addToast: vi.fn() }) }));

function resultEvent(taskId = 'parent', kind = 'render', code = 'E_INTERRUPTED', state = 'failed', seq = 1): AgentEvent {
  return { session_id: 'S1', run_id: '', seq, timestamp: '', type: 'execution_result',
    payload: { task_id: taskId, kind, state, files: [], output_dir: 'D:/out',
      error: { code, message: '服务重启导致任务中断' }, text: '制作失败' } };
}

function confirmation(kind = 'render', action = 'retry_execution'): AgentConfirmation {
  return { confirmation_id: 'C1', digest: 'digest1', state: 'pending', action,
    args: { source_task_id: 'parent', kind, plan_revision: 3, output_dir: 'D:/original-output',
      source_request: { inputs: { private_payload_marker: true }, options: { width: 320, height: 256, fps: 30 } } } };
}

function snapshot(confirmations: AgentConfirmation[] = []): AgentSessionSnapshot {
  return {
    session: { session_id: 'S1', workspace: 'agent', state: 'idle', material_root: '', output_dir: 'D:/new-output',
      plan_revision: 8, asset_manifest_revision: 0, last_run_id: '' },
    manifest: { revision: 0, assets: [], errors: [] },
    plan: { plan_id: 'P1', session_id: 'S1', revision: 8, mode: 'shots', options: { width: 640, height: 512 },
      shots: [{ index: 0, asset_id: 'a1', source_start_seconds: 0.5, source_end_seconds: 2.5,
        timeline_start_seconds: 0, timeline_end_seconds: 2 }], unsupported: [] },
    pending_confirmations: confirmations, active_run_id: '', tools: [], events_seq: 0,
  };
}

function button(wrapper: VueWrapper, text: string) {
  const found = wrapper.findAll('button').find(item => item.text().includes(text));
  if (!found) throw new Error(`Missing button: ${text}`);
  return found;
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(release => { resolve = release; });
  return { promise, resolve };
}

describe('中断任务按原方案重试', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.spyOn(agentSessionApi, 'getSelection').mockResolvedValue({ session_id: 'S1', revision: 1 });
    vi.spyOn(agentSessionApi, 'getSession').mockResolvedValue(snapshot());
    vi.spyOn(agentSessionApi, 'listMessages').mockResolvedValue({ messages: [] });
    vi.spyOn(agentSessionApi, 'listEvents').mockResolvedValue({ events: [resultEvent()], latest_seq: 1 });
    vi.spyOn(agentSessionApi, 'eventStreamUrl').mockReturnValue('/stream');
    vi.spyOn(agentSessionApi, 'authHeaders').mockReturnValue({});
    vi.stubGlobal('fetch', vi.fn().mockImplementation(() => new Promise(() => {})));
  });
  afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); localStorage.clear(); });

  it('只在 E_INTERRUPTED 失败卡显示入口，并保留父任务标识', async () => {
    const events = [resultEvent(), resultEvent('preview', 'preview', 'E_INTERRUPTED', 'failed', 2),
      resultEvent('other', 'render', 'E_FFMPEG', 'failed', 3),
      resultEvent('done', 'render', 'E_INTERRUPTED', 'succeeded', 4),
      resultEvent('cancelled', 'render', 'E_INTERRUPTED', 'cancelled', 5)];
    vi.mocked(agentSessionApi.listEvents).mockResolvedValue({ events, latest_seq: 5 });
    const wrapper = mount(AgentChatView); await flushPromises();
    expect(wrapper.findAll('[data-testid="retry-execution"]')).toHaveLength(2);
    expect(wrapper.get('[data-task-id="parent"] [data-testid="retry-execution"]').text()).toBe('按原方案重试');
    expect(wrapper.find('[data-task-id="preview"] [data-testid="retry-execution"]').exists()).toBe(true);
    wrapper.unmount();
  });

  it('口播成片中断走专用重试工具，固定 client 并复用 speech_render 确认卡', async () => {
    const event = resultEvent('speech-task', 'speech_render', 'E_INTERRUPTED', 'failed', 1);
    vi.mocked(agentSessionApi.listEvents).mockResolvedValue({ events: [event], latest_seq: 1 });
    const c: AgentConfirmation = {
      confirmation_id: 'C-render-retry',
      digest: 'render-retry-digest',
      state: 'pending',
      action: 'speech_render',
      args: {
        type: 'speech_render',
        client_request_id: 'speech-retry_deterministic',
        source_task_id: 'speech-task',
        base_revision: 1,
        video_asset_id: 'video-1',
        audio_asset_ids: ['a1', 'a2'],
        burn_subtitles: true,
        summary: {
          video_name: '六秒画面.mp4',
          total_audio_duration: 4,
          video_duration: 6,
          segment_count: 2,
          voice_description: '原视频音轨替换为分段配音',
          subtitle_description: '烧录字幕',
          burn_subtitles: true,
        },
      },
    };
    const call = vi.spyOn(agentSessionApi, 'callTool').mockImplementation(async () => {
      vi.mocked(agentSessionApi.getSession).mockResolvedValue(snapshot([c]));
      return {
        tool_call_id: 'retry-speech',
        ok: true,
        result: {
          requires_confirmation: true,
          confirmation: c,
          source_task_id: 'speech-task',
        },
      };
    });
    const wrapper = mount(AgentChatView);
    await flushPromises();
    expect(wrapper.find('[data-testid="retry-execution"]').exists()).toBe(false);
    const retry = wrapper.get('[data-testid="retry-speech-render"]');
    expect(retry.text()).toContain('按原配置重试');
    await retry.trigger('click');
    await flushPromises();
    const first = call.mock.calls[0];
    expect(first?.[1]).toBe('retry_speech_render');
    expect(first?.[2]).toMatchObject({
      source_task_id: 'speech-task',
      client_request_id: expect.any(String),
    });
    expect(wrapper.get('.confirm-title').text()).toContain('确认按原配置重试口播成片');
    expect(wrapper.get('[data-testid="speech-render-confirmation-summary"]').text())
      .toContain('原任务：speech-task');
    expect(wrapper.get('[data-testid="confirm-execution"]').text()).toBe('确认重试');
    expect(wrapper.get('[data-testid="execution-status"]').text()).toContain('按原配置重试');

    await retry.trigger('click');
    await flushPromises();
    const second = call.mock.calls[1];
    expect(second?.[2].client_request_id).toBe(first?.[2].client_request_id);
    wrapper.unmount();
  });

  it.each(['preview', 'render'])('%s 重试先展示中文原方案确认摘要，不直接批准', async kind => {
    vi.mocked(agentSessionApi.listEvents).mockResolvedValue({ events: [resultEvent('parent', kind)], latest_seq: 1 });
    const c = confirmation(kind);
    const call = vi.spyOn(agentSessionApi, 'callTool').mockImplementation(async () => {
      vi.mocked(agentSessionApi.getSession).mockResolvedValue(snapshot([c]));
      return { tool_call_id: 'tc1', ok: true, result: { requires_confirmation: true, confirmation: c } };
    });
    const decide = vi.spyOn(agentSessionApi, 'decide');
    const wrapper = mount(AgentChatView); await flushPromises();
    await wrapper.get('[data-testid="retry-execution"]').trigger('click'); await flushPromises();
    expect(call).toHaveBeenCalledWith('S1', 'retry_execution', { task_id: 'parent' });
    expect(decide).not.toHaveBeenCalled();
    const card = wrapper.get('[data-testid="execution-confirmation"]');
    expect(card.text()).toContain(`按原方案重试${kind === 'preview' ? '预览' : '成片'}`);
    expect(card.text()).toContain('原方案 v3');
    expect(card.text()).toContain('D:/original-output');
    expect(card.text()).toContain('320 × 256');
    expect(card.text()).not.toContain('private_payload_marker');
    expect(card.text()).not.toContain('source_request');
    expect(wrapper.get('[data-testid="execution-status"]').text()).toContain('请确认');
    wrapper.unmount();
  });

  it('重试等待时阻止重复点击、新建会话和其他写操作', async () => {
    const gate = deferred<any>();
    const call = vi.spyOn(agentSessionApi, 'callTool').mockReturnValue(gate.promise);
    const wrapper = mount(AgentChatView); await flushPromises();
    const retry = wrapper.get('[data-testid="retry-execution"]');
    await retry.trigger('click'); await flushPromises();
    expect(retry.attributes('disabled')).toBeDefined();
    expect(wrapper.get('[data-testid="new-session"]').attributes('disabled')).toBeDefined();
    for (const label of ['生成逐镜方案', '生成策略方案', '应用参数修改', '校验方案', '渲染前 10 秒预览', '开始制作']) {
      expect(button(wrapper, label).attributes('disabled')).toBeDefined();
      await button(wrapper, label).trigger('click');
    }
    await retry.trigger('click');
    expect(call).toHaveBeenCalledTimes(1);
    gate.resolve({ tool_call_id: 'tc1', ok: true, result: { state: 'unknown', observed: 'unknown' } });
    await flushPromises();
    expect(retry.attributes('disabled')).toBeUndefined();
    wrapper.unmount();
  });

  it('已有写操作尚未完成时不能重试', async () => {
    const call = vi.spyOn(agentSessionApi, 'callTool');
    const wrapper = mount(AgentChatView); await flushPromises();
    const store = useAgentSessionStore(); store.pendingOps = 1;
    await flushPromises();
    expect(wrapper.get('[data-testid="retry-execution"]').attributes('disabled')).toBeDefined();
    await wrapper.get('[data-testid="retry-execution"]').trigger('click');
    expect(call).not.toHaveBeenCalled();
    store.pendingOps = 0; wrapper.unmount();
  });

  it.each(['throw', 'tool'])('%s 失败显示服务端原因并恢复操作', async mode => {
    const call = vi.spyOn(agentSessionApi, 'callTool');
    if (mode === 'throw') call.mockRejectedValue(new Error('原素材已移动，请重新导入'));
    else call.mockResolvedValue({ tool_call_id: 'tc1', ok: false, result: { code: 'E_RETRY_SOURCE', message: '原素材已移动，请重新导入' } });
    const wrapper = mount(AgentChatView); await flushPromises();
    await wrapper.get('[data-testid="retry-execution"]').trigger('click'); await flushPromises();
    expect(wrapper.text()).toContain('原素材已移动，请重新导入');
    expect(wrapper.get('[data-testid="retry-execution"]').attributes('disabled')).toBeUndefined();
    wrapper.unmount();
  });

  it.each([['queued', '正在排队'], ['running', '制作中'], ['succeeded', '已完成'], ['failed', '失败'], ['cancelled', '已取消']])(
    '已有子任务 %s 显示具体状态', async (state, text) => {
      vi.spyOn(agentSessionApi, 'callTool').mockResolvedValue({ tool_call_id: 'tc1', ok: true,
        result: { task_id: 'child', state, created: false, source_task_id: 'parent' } });
      const decide = vi.spyOn(agentSessionApi, 'decide');
      const wrapper = mount(AgentChatView); await flushPromises();
      await wrapper.get('[data-testid="retry-execution"]').trigger('click'); await flushPromises();
      const status = wrapper.get('[data-testid="execution-status"]').text();
      expect(status).toContain('child'); expect(status).toContain(text);
      expect(decide).not.toHaveBeenCalled();
      expect(wrapper.find('[data-testid="execution-confirmation"]').exists()).toBe(false);
      wrapper.unmount();
    });

  it('未知子任务提示先查询进度', async () => {
    vi.spyOn(agentSessionApi, 'callTool').mockResolvedValue({ tool_call_id: 'tc1', ok: true,
      result: { state: 'unknown', observed: 'unknown', found: false, source_task_id: 'parent' } });
    const wrapper = mount(AgentChatView); await flushPromises();
    await wrapper.get('[data-testid="retry-execution"]').trigger('click'); await flushPromises();
    expect(wrapper.get('[data-testid="execution-status"]').text()).toContain('查询制作进度');
    expect(wrapper.find('[data-testid="execution-confirmation"]').exists()).toBe(false);
    wrapper.unmount();
  });

  it('恢复会话内另一待核查任务时显示其真实身份与完成状态', async () => {
    const other = resultEvent('other-pending', 'preview', '', 'succeeded', 2);
    other.payload.error = null;
    vi.spyOn(agentSessionApi, 'callTool').mockImplementation(async () => {
      vi.mocked(agentSessionApi.listEvents).mockResolvedValue({ events: [resultEvent(), other], latest_seq: 2 });
      return { tool_call_id: 'tc1', ok: true,
        result: { task_id: 'other-pending', state: 'queued', observed: 'recovered' } };
    });
    const wrapper = mount(AgentChatView); await flushPromises();
    await wrapper.get('[data-testid="retry-execution"]').trigger('click'); await flushPromises();
    expect(wrapper.get('[data-testid="execution-status"]').text()).toBe('已找到待核查任务 other-pending：已完成。');
    expect(wrapper.find('[data-testid="execution-confirmation"]').exists()).toBe(false);
    wrapper.unmount();
  });

  it('确认执行期间防止重复批准，刷新后展示新任务结果与原失败卡', async () => {
    vi.mocked(agentSessionApi.getSession).mockResolvedValue(snapshot([confirmation()]));
    const gate = deferred<Record<string, unknown>>();
    const decide = vi.spyOn(agentSessionApi, 'decide').mockReturnValue(gate.promise);
    const wrapper = mount(AgentChatView); await flushPromises();
    const approve = wrapper.get('[data-testid="confirm-execution"]');
    await approve.trigger('click'); await flushPromises();
    expect(approve.attributes('disabled')).toBeDefined();
    await approve.trigger('click');
    expect(decide).toHaveBeenCalledTimes(1);
    expect(decide).toHaveBeenCalledWith('S1', 'C1', 'approve', 'digest1', false);
    expect(wrapper.get('[data-testid="new-session"]').attributes('disabled')).toBeDefined();
    const child = resultEvent('child', 'render', '', 'succeeded', 2);
    child.payload.error = null;
    vi.mocked(agentSessionApi.getSession).mockResolvedValue(snapshot());
    vi.mocked(agentSessionApi.listEvents).mockResolvedValue({ events: [resultEvent(), child], latest_seq: 2 });
    gate.resolve({ ok: true, state: 'approved', result: { task_id: 'child', state: 'queued', source_task_id: 'parent' } });
    await flushPromises();
    expect(wrapper.get('[data-task-id="parent"]').text()).toContain('出片失败');
    expect(wrapper.get('[data-task-id="child"]').text()).toContain('已完成');
    expect(wrapper.get('[data-testid="execution-status"]').text()).toContain('已完成');
    wrapper.unmount();
  });

  it('取消重试确认调用原确认接口', async () => {
    vi.mocked(agentSessionApi.getSession).mockResolvedValue(snapshot([confirmation('preview')]));
    const decide = vi.spyOn(agentSessionApi, 'decide').mockImplementation(async () => {
      vi.mocked(agentSessionApi.getSession).mockResolvedValue(snapshot());
      return { ok: true, state: 'rejected' };
    });
    const call = vi.spyOn(agentSessionApi, 'callTool');
    const wrapper = mount(AgentChatView); await flushPromises();
    await button(wrapper, '取消').trigger('click'); await flushPromises();
    expect(decide).toHaveBeenCalledWith('S1', 'C1', 'reject', 'digest1', false);
    expect(call).not.toHaveBeenCalled();
    expect(wrapper.find('[data-testid="execution-confirmation"]').exists()).toBe(false);
    wrapper.unmount();
  });

  it('原有开始制作确认仍显示原参数并可批准', async () => {
    vi.mocked(agentSessionApi.getSession).mockResolvedValue(snapshot([confirmation('render', 'start_render')]));
    const decide = vi.spyOn(agentSessionApi, 'decide').mockResolvedValue({ ok: true });
    const wrapper = mount(AgentChatView); await flushPromises();
    expect(wrapper.get('.confirm-title').text()).toContain('start_render');
    expect(wrapper.get('.confirm-card pre').text()).toContain('source_request');
    await button(wrapper, '确认执行').trigger('click'); await flushPromises();
    expect(decide).toHaveBeenCalledWith('S1', 'C1', 'approve', 'digest1', false);
    wrapper.unmount();
  });
});
