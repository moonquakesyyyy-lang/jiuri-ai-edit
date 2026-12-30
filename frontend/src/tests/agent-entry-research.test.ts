// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import AgentChatView from '../views/AgentChatView.vue';
import Sidebar from '../components/common/Sidebar.vue';
import { useAppStore } from '../stores/app-state';
import { useReplicateStore } from '../stores/replicate-store';
import { useAnalysisStore } from '../stores/analysis-store';
import { agentSessionApi } from '../services/agent-session-api';
import { useVideoGenerationStore } from '../stores/video-generation-store';

beforeEach(() => {
  setActivePinia(createPinia());
  useAppStore().currentView = 'agent-chat';
  vi.spyOn(agentSessionApi, 'getSelection').mockResolvedValue({ session_id: 'S1', revision: 1 });
  vi.spyOn(agentSessionApi, 'getSession').mockResolvedValue({
    session: { session_id: 'S1', workspace: 'agent', state: 'idle', material_root: '', output_dir: '',
      plan_revision: 0, asset_manifest_revision: 0, last_run_id: '' },
    manifest: { revision: 0, assets: [], errors: [] }, plan: null,
    pending_confirmations: [], active_run_id: '', tools: [], events_seq: 0,
  });
  vi.spyOn(agentSessionApi, 'listMessages').mockResolvedValue({ messages: [] });
  vi.spyOn(agentSessionApi, 'listEvents').mockResolvedValue({ events: [], latest_seq: 0 });
  vi.spyOn(agentSessionApi, 'eventStreamUrl').mockReturnValue('/stream');
  vi.spyOn(agentSessionApi, 'authHeaders').mockReturnValue({});
  vi.stubGlobal('fetch', vi.fn().mockImplementation(() => new Promise(() => {})));
});
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); localStorage.clear(); });

function resultEvent(tool: string, result: any, seq = 1) {
  return { session_id: 'S1', run_id: 'r1', seq, type: 'tool_result', timestamp: '',
    payload: { tool_call_id: `t${seq}`, tool, ok: true, result } };
}

describe('Agent 主入口与资料入口', () => {
  it('对话音频草稿核对归属后打开共享面板，等待用户处理', async () => {
    vi.mocked(agentSessionApi.listEvents).mockResolvedValue({ latest_seq: 1, events: [resultEvent('prepare_audio_post', {
      audio_draft: {task_id: 'T-audio', preset: 'original'},
    })] });
    const call = vi.spyOn(agentSessionApi, 'callTool').mockResolvedValue({ok: true,
      result: {audio_draft: {task_id: 'T-audio', preset: 'original'}}} as any);
    const wrapper = mount(AgentChatView, {global: {stubs: {AudioPostPanel: {
      name: 'AudioPostPanel', props: ['taskId', 'initialPreset'], template: '<div />',
    }}}});
    await flushPromises();
    await wrapper.get('[data-testid="open-audio-draft"]').trigger('click');
    await flushPromises();
    expect(call).toHaveBeenCalledWith('S1', 'prepare_audio_post', {task_id: 'T-audio', preset: 'original'});
    const panel = wrapper.findComponent({name: 'AudioPostPanel'});
    expect(panel.props()).toMatchObject({taskId: 'T-audio', initialPreset: 'original'});
    expect(useAppStore().currentView).toBe('agent-chat');
    wrapper.unmount();
  });

  it('对话准备镜头草稿时复核当前采用区间，保留费用确认', async () => {
    vi.mocked(agentSessionApi.listEvents).mockResolvedValue({ latest_seq: 1, events: [resultEvent('prepare_reference_shot', {
      analysis: { analysis_id: 'A1', reference_asset_id: 'ref1' },
      generation_draft: { shot_id: 'shot_001', reference_start_seconds: 0, reference_end_seconds: 2,
        prompt: '桌上书本翻页，镜头推进' },
    })] });
    const replicate = useReplicateStore();
    replicate.referenceAssetId = 'ref1';
    replicate.shots = [{ shot_id: 'shot_001', reference_start_seconds: 0, reference_end_seconds: 2,
      source_asset_id: '', source_start_seconds: 0, source_end_seconds: 2 }];
    vi.spyOn(replicate, 'restoreDraftAssets').mockResolvedValue();
    vi.spyOn(replicate, 'loadDefaultOutputDir').mockResolvedValue();
    const analysis = useAnalysisStore();
    vi.spyOn(analysis, 'selectAnalysis').mockImplementation(async () => {
      analysis.currentMeta = { analysis_id: 'A1', reference_asset_id: 'ref1', state: 'partial' } as any;
      analysis.currentResult = { confirmation: { confirmed_shot_ids: ['shot_001'] } } as any;
    });
    const adopt = vi.spyOn(analysis, 'loadAdoptPlan').mockResolvedValue({ready: true,
      shot_mapping: [{...replicate.shots[0], reference_end_seconds: 1.5}]} as any);
    const wrapper = mount(AgentChatView, { global: { stubs: { AgentReferenceWorkspace: true } } });
    await flushPromises();
    await wrapper.get('[data-testid="prepare-reference-generation"]').trigger('click');
    await flushPromises();
    expect(useVideoGenerationStore().target).toBeNull();
    expect(wrapper.text()).toContain('请先确认并采用当前镜头区间');
    adopt.mockResolvedValue({ready: true, shot_mapping: [{...replicate.shots[0]}]} as any);
    await wrapper.get('[data-testid="prepare-reference-generation"]').trigger('click');
    await flushPromises();
    expect(useVideoGenerationStore().target?.returnView).toBe('agent-chat');
    expect(useVideoGenerationStore().prompt).toBe('桌上书本翻页，镜头推进');
    expect(useVideoGenerationStore().feeConfirmed).toBe(false);
    expect(useAppStore().currentView).toBe('agent-chat');
    wrapper.unmount();
  });
  it('侧栏保留创作主入口，专业流程从首页workflow进入', async () => {
    const app = useAppStore();
    expect(app.currentView).toBe('agent-chat');
    const wrapper = mount(Sidebar);
    expect(wrapper.findAll('[data-view]').map(item => item.attributes('data-view')))
      .toEqual(['creation-home', 'direct-gen', 'projects', 'assets', 'tasks', 'local-ops', 'settings']);
    expect(wrapper.find('[data-view="mix"]').exists()).toBe(false);
    expect(wrapper.find('[data-view="replicate"]').exists()).toBe(false);
    expect(wrapper.find('[data-view="agent-chat"]').exists()).toBe(false);
    expect(wrapper.get('[data-view="creation-home"] .nav-label').text()).toBe('创作工作台');
    expect(wrapper.findAll('[data-testid="toggle-session-list"]')).toHaveLength(1);
    expect(wrapper.findAll('[data-testid="toggle-project-list"]')).toHaveLength(1);
    expect(wrapper.get('[data-view="creation-home"]').attributes('aria-current')).toBe('page');
    app.currentView = 'mix';
    expect(wrapper.get('[data-view="creation-home"]').attributes('aria-current')).toBe('page');
    await wrapper.get('[data-view="creation-home"]').trigger('click');
    expect(app.currentView).toBe('creation-home');
    wrapper.unmount();
  });

  it('显示可点击来源，过滤脚本协议并以文本显示摘要', async () => {
    vi.mocked(agentSessionApi.listEvents).mockResolvedValue({ latest_seq: 1, events: [resultEvent('research_web', {
      sources: [{ title: '节奏来源', url: 'https://example.org/books', snippet: '<img onerror="alert(1)">' },
        { title: 'script', url: 'javascript:alert(1)' }],
    })] });
    const wrapper = mount(AgentChatView);
    await flushPromises();
    const links = wrapper.findAll('.research-sources a');
    expect(links).toHaveLength(1);
    expect(links[0].attributes('href')).toBe('https://example.org/books');
    expect(wrapper.find('.research-sources img').exists()).toBe(false);
    const copy = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal('navigator', { clipboard: { writeText: copy } });
    await wrapper.get('[data-testid="copy-research-source"]').trigger('click');
    await flushPromises();
    expect(copy).toHaveBeenCalledWith('https://example.org/books');
    wrapper.unmount();
  });

  it('从拆解卡进入原逐镜工作区，保留分析编号', async () => {
    vi.mocked(agentSessionApi.listEvents).mockResolvedValue({ latest_seq: 1, events: [resultEvent('analyze_reference', {
      analysis: { analysis_id: 'A1', reference_asset_id: 'ref1' },
    })] });
    const replicate = useReplicateStore();
    const restore = vi.spyOn(replicate, 'restoreDraftAssets').mockResolvedValue();
    const select = vi.spyOn(useAnalysisStore(), 'selectAnalysis').mockResolvedValue();
    const wrapper = mount(AgentChatView);
    await flushPromises();
    await wrapper.get('[data-testid="open-reference-analysis"]').trigger('click');
    await flushPromises();
    expect(restore).toHaveBeenCalledOnce();
    expect(select).toHaveBeenCalledWith('A1');
    expect(replicate.referenceAssetId).toBe('ref1');
    expect(replicate.subMode).toBe('quick');
    expect(useAppStore().currentView).toBe('replicate');
    wrapper.unmount();
  });

  it('已有另一参考片草稿时保留原选择', async () => {
    vi.mocked(agentSessionApi.listEvents).mockResolvedValue({ latest_seq: 1, events: [resultEvent('analyze_reference', {
      analysis: { analysis_id: 'A1', reference_asset_id: 'ref1' },
    })] });
    const replicate = useReplicateStore();
    replicate.referenceAssetId = 'existing';
    const wrapper = mount(AgentChatView);
    await flushPromises();
    await wrapper.get('[data-testid="open-reference-analysis"]').trigger('click');
    await flushPromises();
    expect(replicate.referenceAssetId).toBe('existing');
    expect(useAppStore().currentView).toBe('agent-chat');
    expect(wrapper.text()).toContain('已有另一份参考片草稿');
    wrapper.unmount();
  });

  it('桌面复制来源使用已认证桌面桥', async () => {
    vi.mocked(agentSessionApi.listEvents).mockResolvedValue({ latest_seq: 1, events: [resultEvent('research_web', {
      sources: [{ title: '来源', url: 'https://example.org/source' }],
    })] });
    const copyText = vi.fn().mockResolvedValue(true);
    const prior = window.jiuriDesktop;
    window.jiuriDesktop = {host: 'electron', copyText} as any;
    const wrapper = mount(AgentChatView);
    try {
      await flushPromises();
      await wrapper.get('[data-testid="copy-research-source"]').trigger('click');
      await flushPromises();
      expect(copyText).toHaveBeenCalledWith('https://example.org/source');
    } finally {
      wrapper.unmount();
      window.jiuriDesktop = prior;
    }
  });
});
