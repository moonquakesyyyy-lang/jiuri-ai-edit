// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { mount, type VueWrapper } from '@vue/test-utils';
import { nextTick } from 'vue';
import { createPinia, setActivePinia } from 'pinia';
import CreationContextPanel from '../components/agent/CreationContextPanel.vue';
import { useAgentSessionStore } from '../stores/agent-session-store';
import type { AgentSessionSnapshot, AgentToolPolicy } from '../services/agent-session-api';

const wrappers: VueWrapper[] = [];

function snapshot(toolPolicy?: AgentToolPolicy): AgentSessionSnapshot {
  return {
    session: {
      session_id: 'S1', workspace: 'agent', state: 'idle', material_root: '', output_dir: '',
      plan_revision: 0, asset_manifest_revision: 0, last_run_id: '',
    },
    manifest: { revision: 0, assets: [], errors: [] },
    plan: null,
    pending_confirmations: [],
    tools: [
      { name: 'propose_plan', label: '生成剪辑方案', description: '', capability: 'plan',
        read_only: false, requires_confirmation: false, args: {} },
      { name: 'inspect_materials', label: '检查素材', description: '', capability: 'read',
        read_only: true, requires_confirmation: false, args: {} },
      { name: 'start_render', label: '开始制作', description: '', capability: 'render',
        read_only: false, requires_confirmation: true, args: {} },
    ],
    tool_policy: toolPolicy,
    active_run_id: '', events_seq: 0,
  };
}

function mountPanel() {
  const wrapper = mount(CreationContextPanel);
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

describe('创作上下文工具可用性', () => {
  it.each([
    ['empty', '等待需求'],
    ['materials', '素材准备'],
    ['plan', '方案设计'],
    ['story', '故事分镜'],
    ['speech', '口播配音'],
    ['subtitle', '字幕处理'],
    ['precut', '精剪准备'],
    ['pending', '等待处理'],
    ['unknown', '状态待确认'],
    ['result', '查看结果'],
    ['archived', '已归档'],
  ])('阶段 %s 显示为 %s', (stage, label) => {
    const store = useAgentSessionStore();
    store.snapshot = snapshot({ stage, tools: ['propose_plan'], groups: [], unavailable: [] });
    const wrapper = mountPanel();
    expect(wrapper.get('[data-testid="context-tool-policy-stage"]').text()).toBe(`当前阶段：${label}`);
  });

  it('旧服务没有 tool_policy 时不展示工具区', () => {
    const wrapper = mountPanel();
    expect(wrapper.find('[data-testid="context-tool-policy"]').exists()).toBe(false);
  });

  it('展示中文阶段、可用数量和不可用原因，工具名使用快照标签', () => {
    const store = useAgentSessionStore();
    store.snapshot = snapshot({
      stage: 'plan',
      tools: ['propose_plan', 'inspect_materials'],
      groups: ['plan'],
      unavailable: [{ tool: 'inspect_materials', reason: '还没有导入素材' }],
    });
    const wrapper = mountPanel();
    const section = wrapper.get('[data-testid="context-tool-policy"]');
    expect(wrapper.get('[data-testid="context-tool-policy-stage"]').text()).toBe('当前阶段：方案设计');
    expect(wrapper.get('[data-testid="context-tool-policy-count"]').text()).toBe('可用 2 项');
    const details = section.get('[data-testid="context-tool-unavailable"]');
    expect(details.attributes('open')).toBeUndefined();
    expect(details.get('summary').text()).toContain('1 项不可用原因');
    expect(details.text()).toContain('检查素材');
    expect(details.text()).toContain('还没有导入素材');
    expect(details.text()).not.toContain('inspect_materials');
  });

  it('未登记或标签未知的工具不泄露内部名称，未知阶段显示通用中文标签', () => {
    const store = useAgentSessionStore();
    const fixture = snapshot({
      stage: 'unmapped_stage',
      tools: [],
      groups: [],
      unavailable: [
        { tool: 'private_tool', reason: '当前项目缺少所需文件' },
        { tool: 'ghost_tool', reason: '暂时无法读取' },
      ],
    });
    fixture.tools.push({ name: 'private_tool', label: 'unknown', description: '', capability: 'read',
      read_only: true, requires_confirmation: false, args: {} });
    store.snapshot = fixture;
    const wrapper = mountPanel();
    const details = wrapper.get('[data-testid="context-tool-unavailable"]');
    expect(wrapper.get('[data-testid="context-tool-policy-stage"]').text()).toBe('当前阶段：当前阶段');
    expect(details.text()).toContain('相关能力');
    expect(details.text()).toContain('当前项目缺少所需文件');
    expect(details.text()).toContain('暂时无法读取');
    expect(details.text()).not.toContain('private_tool');
    expect(details.text()).not.toContain('ghost_tool');
    expect(details.text()).not.toContain('unknown');
  });

  it('快照刷新后同步阶段、数量与不可用原因，会话切换后隐藏', async () => {
    const store = useAgentSessionStore();
    store.snapshot = snapshot({
      stage: 'plan', tools: ['propose_plan'], groups: ['plan'], unavailable: [],
    });
    const wrapper = mountPanel();
    expect(wrapper.get('[data-testid="context-tool-policy-stage"]').text()).toBe('当前阶段：方案设计');
    expect(wrapper.find('[data-testid="context-tool-unavailable"]').exists()).toBe(false);
    store.snapshot = snapshot({
      stage: 'result', tools: ['start_render'], groups: ['result'],
      unavailable: [{ tool: 'start_render', reason: '还没有确认制作方案' }],
    });
    await nextTick();
    expect(wrapper.get('[data-testid="context-tool-policy-stage"]').text()).toBe('当前阶段：查看结果');
    expect(wrapper.get('[data-testid="context-tool-policy-count"]').text()).toBe('可用 1 项');
    expect(wrapper.get('[data-testid="context-tool-unavailable"]').text()).toContain('开始制作');
    store.sessionId = 'S2';
    await nextTick();
    expect(wrapper.find('[data-testid="context-tool-policy"]').exists()).toBe(false);
  });
});
