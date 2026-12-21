// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { mount, type VueWrapper } from '@vue/test-utils';
import { nextTick } from 'vue';
import { createPinia, setActivePinia } from 'pinia';
import CreationContextPanel from '../components/agent/CreationContextPanel.vue';
import { useAgentSessionStore } from '../stores/agent-session-store';
import { useTaskStore } from '../stores/task-store';
import type { AgentEvent, AgentSessionSnapshot } from '../services/agent-session-api';
import type { TaskSnapshot } from '../types/task';

const wrappers: VueWrapper[] = [];
function snapshot(): AgentSessionSnapshot {
  return {
    session: { session_id: 'S1', workspace: 'agent', state: 'idle', material_root: '', output_dir: '', plan_revision: 3, asset_manifest_revision: 1, last_run_id: '' },
    plan: { plan_id: 'P1', session_id: 'S1', revision: 3, mode: 'shots', options: {}, unsupported: [], rationale: '图书翻页开场',
      shots: [0, 1].map(index => ({ index, asset_id: 'book', source_start_seconds: index * 2, source_end_seconds: index * 2 + 2, timeline_start_seconds: index * 2, timeline_end_seconds: index * 2 + 2 })) },
    manifest: { revision: 1, assets: [{ asset_id: 'book', name: '图书.mp4', path: '/book.mp4' }], errors: [] },
    pending_confirmations: [{ confirmation_id: 'C1', action: 'start_render', args: {}, digest: 'digest', state: 'pending' }],
    tools: [], watching_tasks: ['T-watching'], active_run_id: '', events_seq: 0,
  };
}
function event(seq: number, type: string, payload: Record<string, unknown>, sessionId = 'S1'): AgentEvent {
  return { seq, session_id: sessionId, run_id: 'R1', timestamp: '', type, payload };
}
function tool(seq: number, name: string, result: Record<string, unknown>, sessionId = 'S1') {
  return event(seq, 'tool_result', { tool_call_id: `call-${seq}`, tool: name, ok: true, result }, sessionId);
}
function task(id: string, state: TaskSnapshot['state'] = 'running'): TaskSnapshot {
  return { task_id: id, client_request_id: id, state, type: 'mix', stage: '渲染', progress: 42, seq: 1, result: null, error: null, output_dir: '', created_at: '', updated_at: '' };
}
function render(selectedShotIndex: number | null = null) {
  const wrapper = mount(CreationContextPanel, { props: { selectedShotIndex } });
  wrappers.push(wrapper);
  return wrapper;
}
beforeEach(() => {
  setActivePinia(createPinia());
  const store = useAgentSessionStore();
  store.sessionId = 'S1';
  store.snapshot = snapshot();
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('Unexpected request')));
});
afterEach(() => {
  wrappers.splice(0).forEach(wrapper => wrapper.unmount());
  expect(fetch).not.toHaveBeenCalled();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
});

describe('创作上下文与执行轨迹', () => {
  it('展示方案版本、真实素材与待确认数量', () => {
    const wrapper = render();
    expect(wrapper.get('[data-testid="context-plan"]').text()).toContain('逐镜方案 · v3 · 2 镜');
    expect(wrapper.get('[data-testid="context-assets"]').text()).toContain('图书.mp4');
    expect(wrapper.get('[data-testid="context-confirmation-count"]').text()).toBe('1 项');
    expect(wrapper.find('[data-testid="context-selected-shot"]').exists()).toBe(false);
    expect(wrapper.get('details').attributes('open')).toBeDefined();
  });

  it('选镜与围绕镜头提需求分别通知父页面，当前镜头由 props 决定', async () => {
    const wrapper = render(0);
    expect(wrapper.get('[data-shot-index="0"]').attributes('aria-current')).toBe('true');
    await wrapper.get('[data-shot-index="1"]').trigger('click');
    expect(wrapper.emitted('select-shot')).toEqual([[1]]);
    expect(wrapper.get('[data-testid="context-selected-shot"]').text()).toBe('当前第 1 镜');
    await wrapper.setProps({ selectedShotIndex: 1 });
    await wrapper.get('[data-testid="context-use-shot"]').trigger('click');
    expect(wrapper.emitted('use-shot')).toEqual([[1]]);
    expect(wrapper.get('[data-testid="context-selected-shot"]').text()).toBe('当前第 2 镜');
    await wrapper.get('[data-testid="context-focus-plan"]').trigger('click');
    expect(wrapper.emitted('focus-plan')).toEqual([[]]);
  });

  it('方案更新后同步镜头与版本，删除的镜头停止显示为当前镜头', async () => {
    const wrapper = render(1);
    const store = useAgentSessionStore();
    store.snapshot!.plan = { ...store.plan!, revision: 4, shots: [store.plan!.shots[0]] };
    store.snapshot!.pending_confirmations = [];
    await nextTick();
    expect(wrapper.get('[data-testid="context-plan"]').text()).toContain('v4 · 1 镜');
    expect(wrapper.findAll('[data-shot-index]')).toHaveLength(1);
    expect(wrapper.find('[data-testid="context-selected-shot"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="context-use-shot"]').exists()).toBe(false);
    expect(wrapper.get('[data-testid="context-confirmation-count"]').text()).toBe('0 项');
    expect(wrapper.emitted('select-shot')).toBeUndefined();
  });

  it('任务只取当前会话的等待任务和结果，详情缺失时保留真实结果状态', async () => {
    useTaskStore().taskMap = { 'T-watching': task('T-watching'), 'T-other': task('T-other') };
    useAgentSessionStore().events = [
      event(1, 'execution_result', { task_id: 'T-done', state: 'succeeded' }),
      event(2, 'execution_result', { task_id: 'T-other', state: 'failed' }, 'S-other'),
    ];
    const wrapper = render();
    expect(wrapper.get('[data-testid="context-tasks"]').text()).toContain('2 个');
    expect(wrapper.find('[data-context-task="T-other"]').exists()).toBe(false);
    expect(wrapper.get('[data-context-task="T-done"]').text()).toContain('已完成');
    expect(wrapper.get('[data-context-task="T-watching"]').text()).toContain('执行中');
    await wrapper.get('[data-context-task="T-done"]').trigger('click');
    expect(wrapper.emitted('focus-task')).toEqual([['T-done']]);
  });

  it('会话切换时隐藏旧快照、旧工具与旧任务', async () => {
    const store = useAgentSessionStore();
    store.events = [tool(1, 'research_web', { sources: [{ url: 'https://example.org/old', title: '旧调研' }] }), event(2, 'execution_result', { task_id: 'T-old', state: 'failed' })];
    const wrapper = render(0);
    store.sessionId = 'S2';
    await nextTick();
    expect(wrapper.get('[data-testid="context-plan"]').text()).not.toContain('v3');
    expect(wrapper.get('[data-testid="context-assets"]').text()).not.toContain('图书.mp4');
    expect(wrapper.findAll('[data-context-task]')).toHaveLength(0);
    expect(wrapper.findAll('[data-context-step]')).toHaveLength(0);
    expect(wrapper.get('[data-testid="context-confirmation-count"]').text()).toBe('0 项');
  });

  it('调研来源只呈现 HTTP 与 HTTPS 链接，标题按文本渲染', () => {
    useAgentSessionStore().events = [tool(1, 'research_web', { sources: [
      { url: 'https://example.org/books', title: '<img src=x onerror=alert(1)>' },
      { url: 'http://example.org/guide', title: '资料' },
      { url: 'javascript:alert(1)', title: '脚本' }, { url: 'data:text/html,test' },
      { url: 'file:///tmp/local' }, { url: '/relative' }, null, { url: 42 },
    ] })];
    const wrapper = render();
    const links = wrapper.findAll('.source-list a');
    expect(links.map(link => link.attributes('href'))).toEqual(['https://example.org/books', 'http://example.org/guide']);
    expect(links[0].text()).toContain('<img src=x onerror=alert(1)>');
    expect(wrapper.find('img').exists()).toBe(false);
    expect(links[0].attributes('rel')).toBe('noopener noreferrer');
  });

  it('轨迹定位对应当前方案与会话任务，旧版本只保留步骤', async () => {
    const store = useAgentSessionStore();
    store.events = [
      tool(1, 'propose_plan', { plan: { ...store.plan!, revision: 2 } }),
      tool(2, 'edit_shots', { plan: { ...store.plan! } }),
      tool(3, 'observe_execution', { task_id: 'T-watching' }),
      tool(4, 'observe_execution', { task_id: 'T-unrelated' }),
    ];
    const wrapper = render();
    expect(wrapper.findAll('[data-testid="trace-focus-plan"]')).toHaveLength(1);
    expect(wrapper.findAll('[data-testid="trace-focus-task"]')).toHaveLength(1);
    await wrapper.get('[data-testid="trace-focus-plan"]').trigger('click');
    await wrapper.get('[data-testid="trace-focus-task"]').trigger('click');
    expect(wrapper.emitted('focus-plan')).toEqual([[]]);
    expect(wrapper.emitted('focus-task')).toEqual([['T-watching']]);
    store.snapshot!.plan!.revision = 4;
    await nextTick();
    expect(wrapper.findAll('[data-testid="trace-focus-plan"]')).toHaveLength(0);
  });

  it('轨迹保留最近六步并显示实际失败与结果缺失状态', () => {
    const store = useAgentSessionStore();
    store.events = [
      ...Array.from({ length: 6 }, (_, index) => tool(index + 1, `step-${index + 1}`, {})),
      event(7, 'tool_result', { tool_call_id: 'failed', tool: 'research_web', ok: false, error: { message: '来源暂不可用' } }),
      event(8, 'tool_started', { tool_call_id: 'waiting', tool: 'inspect_materials', label: '检查素材' }),
      event(9, 'run_finished', {}),
    ];
    const wrapper = render();
    expect(wrapper.findAll('[data-context-step]')).toHaveLength(6);
    expect(wrapper.get('[data-context-step="waiting"]').text()).toContain('未收到结果');
    expect(wrapper.get('[data-context-step="failed"]').text()).toContain('来源暂不可用');
    expect(wrapper.find('[data-context-step="call-1"]').exists()).toBe(false);
  });

  it('镜头导航最多展示 60 镜，越界选中值不产生镜头需求入口', () => {
    const store = useAgentSessionStore();
    const first = store.plan!.shots[0];
    store.snapshot!.plan!.shots = Array.from({ length: 65 }, (_, index) => ({ ...first, index }));
    const wrapper = render(64);
    expect(wrapper.findAll('[data-shot-index]')).toHaveLength(60);
    expect(wrapper.find('[data-testid="context-shot-59"]').exists()).toBe(true);
    expect(wrapper.find('[data-testid="context-shot-60"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="context-use-shot"]').exists()).toBe(false);
  });

  it('镜头事件以方案数组位置定位，兼容不连续的镜头编号', async () => {
    const store = useAgentSessionStore();
    store.snapshot!.plan!.shots[0].index = 8;
    store.snapshot!.plan!.shots[1].index = 12;
    const wrapper = render(1);
    expect(wrapper.get('[data-testid="context-selected-shot"]').text()).toBe('当前第 2 镜');
    await wrapper.get('[data-testid="context-shot-0"]').trigger('click');
    await wrapper.get('[data-testid="context-use-shot"]').trigger('click');
    expect(wrapper.emitted('select-shot')).toEqual([[0]]);
    expect(wrapper.emitted('use-shot')).toEqual([[1]]);
  });

  it('不同会话序号相同时按记录身份过滤工具和结果', () => {
    useAgentSessionStore().events = [
      tool(1, 'research_web', { sources: [] }),
      event(1, 'tool_result', { tool_call_id: 'foreign-call', tool: '外部会话步骤', ok: true, result: {} }, 'S2'),
      event(2, 'execution_result', { task_id: 'T-done', state: 'succeeded' }),
      event(2, 'execution_result', { task_id: 'T-foreign', state: 'failed' }, 'S2'),
    ];
    const wrapper = render();
    expect(wrapper.find('[data-context-step="foreign-call"]').exists()).toBe(false);
    expect(wrapper.find('[data-context-task="T-foreign"]').exists()).toBe(false);
    expect(wrapper.find('[data-context-task="T-done"]').exists()).toBe(true);
  });

  it('已回写的完成结果优先于任务列表中尚未刷新的运行状态', () => {
    useTaskStore().taskMap = { 'T-watching': task('T-watching') };
    useAgentSessionStore().events = [event(1, 'execution_result', { task_id: 'T-watching', state: 'succeeded' })];
    const wrapper = render();
    const row = wrapper.get('[data-context-task="T-watching"]');
    expect(row.text()).toContain('已完成');
    expect(row.text()).not.toContain('执行中');
    expect(row.find('.task-stage').exists()).toBe(false);
  });
});
