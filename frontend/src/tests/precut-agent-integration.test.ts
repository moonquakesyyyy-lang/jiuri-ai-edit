// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils';
import { nextTick } from 'vue';
import { createPinia, setActivePinia } from 'pinia';
import CreationWorkbenchView from '../views/CreationWorkbenchView.vue';
import AgentChatView from '../views/AgentChatView.vue';
import PrecutWorkspace from '../components/agent/PrecutWorkspace.vue';
import SubtitleWorkspace from '../components/agent/SubtitleWorkspace.vue';
import VideoPreviewModal from '../components/common/VideoPreviewModal.vue';
import { useAppStore } from '../stores/app-state';
import { useAgentSessionStore } from '../stores/agent-session-store';
import { useCreationHandoffStore } from '../stores/creation-handoff-store';
import { agentSessionApi, type AgentSessionSnapshot } from '../services/agent-session-api';
import { apiClient } from '../services/api-client';

const wrappers: VueWrapper[] = [];
function precutDraft(revision = 2, sid = 'S1') {
  return { document_id: `precut-${sid}`, session_id: sid, asset_id: 'book-a', revision,
    source_fingerprint: { path: '/reading-a.mp4', size_bytes: 100, mtime_ns: 1 }, source_duration: 8,
    detector: { name: 'ffmpeg-silencedetect', noise_db: -35, min_silence: .4, padding_seconds: .1 },
    candidates: [{ candidate_id: 'c1', detected_start: 2, detected_end: 3, start: 2.1, end: 2.9, duration: .8, reason: 'silence' as const, decision: 'pending' as const }], created_at: '', updated_at: '' };
}
function snapshot(sid = 'S1', revision = 2): AgentSessionSnapshot {
  return { session: { session_id: sid, workspace: 'agent', state: 'idle', material_root: '', output_dir: '', plan_revision: 0, asset_manifest_revision: 1, last_run_id: '' },
    manifest: { revision: 1, assets: [{ asset_id: 'book-a', name: '阅读A.mp4', path: '/reading-a.mp4', duration: 8 }, { asset_id: 'book-b', name: '阅读B.mp4', path: '/reading-b.mp4', duration: 8 }], errors: [] },
    plan: null, precut_draft: precutDraft(revision, sid), subtitle_draft: null, pending_confirmations: [], tools: [], active_run_id: '', watching_tasks: [], events_seq: 0 };
}
function renderAgent() { const wrapper = mount(AgentChatView); wrappers.push(wrapper); return wrapper; }
function mockApi(initial = snapshot()) {
  vi.spyOn(agentSessionApi, 'getSelection').mockResolvedValue({ session_id: initial.session.session_id, revision: 1 });
  vi.spyOn(agentSessionApi, 'getSession').mockResolvedValue(initial);
  vi.spyOn(agentSessionApi, 'listMessages').mockResolvedValue({ messages: [] });
  vi.spyOn(agentSessionApi, 'listEvents').mockResolvedValue({ events: [], latest_seq: 0 });
  vi.spyOn(agentSessionApi, 'eventStreamUrl').mockReturnValue('/stream');
  vi.spyOn(agentSessionApi, 'authHeaders').mockReturnValue({});
  vi.spyOn(agentSessionApi, 'callTool').mockResolvedValue({ tool_call_id: 'fixture', ok: true, result: {} });
  vi.spyOn(agentSessionApi, 'decide').mockResolvedValue({ ok: true, result: {} });
  vi.stubGlobal('fetch', vi.fn().mockImplementation(() => new Promise(() => {})));
}
beforeEach(() => {
  localStorage.clear(); setActivePinia(createPinia()); useAppStore().currentView = 'agent'; mockApi();
  vi.spyOn(apiClient, 'getAsset').mockResolvedValue({ id: 'book-a', asset_id: 'book-a', name: '阅读A.mp4', path: '/reading-a.mp4', duration: 8, duration_seconds: 8, width: 640, height: 360, fps: 30, size_bytes: 100, media_url: 'https://local.test/reading-a.mp4' });
});
afterEach(() => { wrappers.splice(0).forEach(wrapper => wrapper.unmount()); vi.restoreAllMocks(); vi.unstubAllGlobals(); localStorage.clear(); });

describe('精剪父页面集成', () => {
  it('首页 refine 入口在同页内嵌 Agent 打开精剪工作区', async () => {
    const app = useAppStore(); app.currentView = 'creation-home';
    const home = mount(CreationWorkbenchView); wrappers.push(home); await flushPromises();
    await home.get('[data-testid="workflow-refine"]').trigger('click');
    await home.get('[data-testid="open-precut-workspace"]').trigger('click');
    await flushPromises();
    expect(app.currentView).toBe('creation-home');
    expect(useCreationHandoffStore().conversationOpen).toBe(true);
    expect(useCreationHandoffStore().requestedWorkspace).toBeNull();
    expect(home.findAllComponents(AgentChatView)).toHaveLength(1);
    const agent = home.getComponent(AgentChatView);
    expect(agent.props('embedded')).toBe(true);
    expect(agent.props('active')).toBe(true);
    expect(agent.getComponent(PrecutWorkspace).props('active')).toBe(true);
    expect(agent.get('[data-testid="precut-workspace"]').attributes('style') || '').not.toContain('display: none');
    expect(agent.getComponent(SubtitleWorkspace).props('active')).toBe(false);
    expect(agent.get('[data-testid="subtitle-workspace"]').attributes('style') || '').toContain('display: none');
    expect(agent.get('[data-testid="story-draft-workspace"]').attributes('style') || '').toContain('display: none');
    expect(agent.get('[data-testid="agent-plan-workspace"]').attributes('style') || '').toContain('display: none');
  });

  it.each([
    { workflow: 'refine', button: 'open-subtitle-workspace', workspace: 'subtitle' },
    { workflow: 'drama', button: 'open-story-workspace', workspace: 'story' },
  ])('首页 $workspace 入口由同一个内嵌 Agent 打开', async ({ workflow, button, workspace }) => {
    const app = useAppStore(); app.currentView = 'creation-home';
    const home = mount(CreationWorkbenchView); wrappers.push(home); await flushPromises();
    const agent = home.getComponent(AgentChatView);
    const uid = agent.vm.$.uid;
    await home.get(`[data-testid="workflow-${workflow}"]`).trigger('click');
    await home.get(`[data-testid="${button}"]`).trigger('click');
    await flushPromises();
    expect(app.currentView).toBe('creation-home');
    expect(useCreationHandoffStore().conversationOpen).toBe(true);
    expect(useCreationHandoffStore().requestedWorkspace).toBeNull();
    expect(home.findAllComponents(AgentChatView)).toHaveLength(1);
    expect(home.getComponent(AgentChatView).vm.$.uid).toBe(uid);
    expect(agent.getComponent(PrecutWorkspace).props('active')).toBe(false);
    expect(agent.get('[data-testid="precut-workspace"]').attributes('style') || '').toContain('display: none');
    expect(agent.getComponent(SubtitleWorkspace).props('active')).toBe(workspace === 'subtitle');
    expect((agent.get('[data-testid="subtitle-workspace"]').attributes('style') || '').includes('display: none')).toBe(workspace !== 'subtitle');
    expect((agent.get('[data-testid="story-draft-workspace"]').attributes('style') || '').includes('display: none')).toBe(workspace !== 'story');
    expect(agent.get('[data-testid="agent-plan-workspace"]').attributes('style') || '').toContain('display: none');
  });

  it('候选定位事件沿父级打开 VideoPreviewModal 并传入 initialTime', async () => {
    const handoff = useCreationHandoffStore(); handoff.requestedWorkspace = 'precut'; useAppStore().currentView = 'agent-chat';
    const wrapper = renderAgent(); await flushPromises();
    wrapper.getComponent(PrecutWorkspace).vm.$emit('preview-position', 'book-a', 2.1); await flushPromises();
    const modal = wrapper.getComponent(VideoPreviewModal);
    expect(apiClient.getAsset).toHaveBeenCalledWith('book-a'); expect(modal.props('isOpen')).toBe(true);
    expect(modal.props('initialTime')).toBe(2.1); expect(modal.props('filePath')).toBe('/reading-a.mp4');
    expect(modal.props('videoUrl')).toBe('https://local.test/reading-a.mp4');
  });

  it('精剪方案生成后父页面回焦方案区域并收起精剪工作区', async () => {
    const handoff = useCreationHandoffStore(); handoff.requestedWorkspace = 'precut'; useAppStore().currentView = 'agent-chat';
    const wrapper = renderAgent(); await flushPromises();
    const workspace = wrapper.getComponent(PrecutWorkspace);
    workspace.vm.$emit('plan-prepared'); await nextTick();
    expect(workspace.props('active')).toBe(false);
    expect(wrapper.get('[data-testid="agent-plan-workspace"]').attributes('style') || '').not.toContain('display: none');
  });

  it('精剪候选版本更新后方案 provenance 提示旧稿，且来源版本读取 plan binding', async () => {
    const initial = snapshot();
    initial.plan = { plan_id: 'P1', session_id: 'S1', revision: 1, mode: 'shots', options: {}, shots: [], unsupported: [], source: { precut_binding: { document_id: 'precut-S1', revision: 2 } } };
    vi.mocked(agentSessionApi.getSession).mockResolvedValue(initial);
    const wrapper = renderAgent(); await flushPromises();
    expect(wrapper.get('[data-testid="precut-plan-provenance"]').text()).toContain('来自精剪候选 v2');
    useAgentSessionStore().snapshot!.precut_draft = precutDraft(3); await nextTick();
    expect(wrapper.get('[data-testid="precut-plan-provenance"]').text()).toContain('当前候选已有新修订');
  });

  it('跨剪区字幕锁定时间，核对改字后提交完整投影并回到父级方案', async () => {
    const handoff = useCreationHandoffStore(); handoff.requestedWorkspace = 'precut'; useAppStore().currentView = 'agent-chat';
    const wrapper = renderAgent(); await flushPromises();
    const workspace = wrapper.getComponent(PrecutWorkspace);
    vi.mocked(agentSessionApi.callTool).mockResolvedValueOnce({ tool_call_id: 'preview', ok: true, result: { revision: 2, subtitle_revision: 0, asset_id: 'book-a', duration_seconds: 7,
      keep_ranges: [{ source_start_seconds: 0, source_end_seconds: 2, timeline_start_seconds: 0, timeline_end_seconds: 2 }], cut_ranges: [], removed_cue_ids: [], subtitle_review: { cues: [{ cue_id: 'q1', start: 0, end: 1, text: '原文', original_cue_id: 'o1', needs_review: true }], duration_seconds: 7, review_required: true } } });
    await workspace.get('[data-testid="precut-preview-mapping"]').trigger('click'); await flushPromises();
    expect(workspace.get('[data-testid="precut-cue-start-q1"]').attributes('disabled')).toBeDefined();
    await workspace.get('[data-testid="precut-cue-text-q1"]').setValue('改后文字');
    expect(workspace.get('[data-testid="precut-prepare"]').attributes('disabled')).toBeDefined();
    await workspace.get('[data-testid="precut-cue-check-q1"]').setValue(true);
    vi.mocked(agentSessionApi.callTool).mockResolvedValueOnce({ tool_call_id: 'prepare', ok: true, result: { ready: true, plan: { revision: 1, session_id: 'S1' } } });
    await workspace.get('[data-testid="precut-prepare"]').trigger('click'); await flushPromises();
    expect(workspace.emitted('plan-prepared')).toEqual([[]]);
    expect(agentSessionApi.callTool).toHaveBeenLastCalledWith('S1', 'prepare_precut_plan', expect.objectContaining({
      confirm_subtitle_review: true, reviewed_cues: [{ cue_id: 'q1', start: 0, end: 1, text: '改后文字' }],
    }));
    expect(wrapper.get('[data-testid="agent-plan-workspace"]').attributes('style') || '').not.toContain('display: none');
  });
});
