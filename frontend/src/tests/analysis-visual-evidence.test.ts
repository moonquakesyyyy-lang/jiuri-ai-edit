// @vitest-environment happy-dom
import { beforeEach, afterEach, describe, it, expect, vi } from 'vitest';
import { createPinia, setActivePinia } from 'pinia';
import { flushPromises, mount } from '@vue/test-utils';
import AnalysisShotCard from '../components/replicate/AnalysisShotCard.vue';
import AgentReferenceWorkspace from '../components/replicate/AgentReferenceWorkspace.vue';
import { useAnalysisStore } from '../stores/analysis-store';
import { useAgentSessionStore } from '../stores/agent-session-store';
import { useReplicateStore } from '../stores/replicate-store';

beforeEach(() => setActivePinia(createPinia()));
afterEach(() => vi.restoreAllMocks());

describe('逐镜看图证据与对话同步', () => {
  it('已返回的画面描述与缺少看图结果的镜头分别展示', () => {
    const wrapper = mount(AnalysisShotCard, { props: { apiBase: '', selected: false, shot: {
      shot_id: 'shot_1', start: 0, end: 2,
      description: '手指翻开书页，桌面柔光',
      visual_evidence: { observed: true, source: 'vlm', description_available: true },
    } } });
    expect(wrapper.get('[data-testid="analysis-shot-visual-evidence"]').text()).toContain('视觉模型已返回本镜结果');
    expect(wrapper.get('[data-testid="analysis-shot-description"]').text()).toContain('手指翻开书页');
    wrapper.unmount();
    const missing = mount(AnalysisShotCard, { props: { apiBase: '', selected: false, shot: {
      shot_id: 'shot_2', start: 2, end: 4,
      visual_evidence: { observed: false, source: 'deterministic', description_available: false },
      confirmation_reasons: ['no_visual_model'],
    } } });
    expect(missing.get('[data-testid="analysis-shot-visual-evidence"]').text()).toContain('待逐镜看图');
    expect(missing.find('[data-testid="analysis-shot-description"]').exists()).toBe(false);
    missing.unmount();
  });

  it('将当前重跑的分析编号同步到对话，并显示读取失败', async () => {
    const replicate = useReplicateStore();
    vi.spyOn(replicate, 'restoreDraftAssets').mockResolvedValue();
    vi.spyOn(replicate, 'loadDefaultOutputDir').mockResolvedValue();
    const analysis = useAnalysisStore();
    analysis.currentMeta = { analysis_id: 'ana_new', state: 'partial', reference_asset_id: 'ref' };
    analysis.currentResult = { shots: [] };
    const call = vi.spyOn(useAgentSessionStore(), 'callTool').mockResolvedValue({} as never);
    const wrapper = mount(AgentReferenceWorkspace, { global: { stubs: {
      ReferenceAnalysisPanel: true, ShotMappingEditor: true,
    } } });
    await flushPromises();
    await wrapper.get('[data-testid="sync-reference-to-agent"]').trigger('click');
    await flushPromises();
    expect(call).toHaveBeenCalledWith('observe_reference', { analysis_id: 'ana_new' });
    call.mockRejectedValue(new Error('该分析不属于本会话'));
    await wrapper.get('[data-testid="sync-reference-to-agent"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[role="alert"]').text()).toBe('该分析不属于本会话');
    wrapper.unmount();
  });
});
