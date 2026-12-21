// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import CreationWorkbenchView from '../views/CreationWorkbenchView.vue';
import { CREATION_WORKFLOWS } from '../data/creation-workflows';
import { useAppStore } from '../stores/app-state';
import { useCreationHandoffStore } from '../stores/creation-handoff-store';
import { useAgentSessionStore } from '../stores/agent-session-store';
import { agentSessionApi } from '../services/agent-session-api';
import { useProjectSpaceStore } from '../stores/project-space-store';
import { desktopBridge } from '../services/desktop-bridge';
import { apiClient } from '../services/api-client';
import { legacyApi } from '../services/legacy-api';
import { creationProjectApi, emptyBriefContent } from '../services/creation-project-api';

const { submitAgent, openSpeechWorkspace, focusMaterials } = vi.hoisted(() => ({
  submitAgent: vi.fn(),
  openSpeechWorkspace: vi.fn(),
  focusMaterials: vi.fn(),
}));
vi.mock('../views/AgentChatView.vue', async () => {
  const { defineComponent, h } = await import('vue');
  return { default: defineComponent({ name: 'AgentChatView', props: { active: Boolean, embedded: Boolean }, setup(props, { expose }) {
    expose({ submitPrompt: submitAgent, openSpeechWorkspace, focusMaterials });
    return () => h('div', { 'data-testid': 'inline-agent', 'data-active': String(props.active), 'data-embedded': String(props.embedded) });
  } }) };
});
const wrappers: VueWrapper[] = [];
function render() { const wrapper = mount(CreationWorkbenchView); wrappers.push(wrapper); return wrapper; }
beforeEach(() => {
  localStorage.clear(); setActivePinia(createPinia()); useAppStore().currentView = 'creation-home'; useCreationHandoffStore().conversationOpen = false;
  submitAgent.mockReset().mockResolvedValue(true); openSpeechWorkspace.mockReset();
  focusMaterials.mockReset();
  vi.spyOn(agentSessionApi, 'getSelection').mockResolvedValue({ session_id: '', revision: 0 });
  vi.spyOn(apiClient, 'getModelHub').mockResolvedValue({ providers: [], assignments: {}, uses: [], protocols: [], presets: {} });
  vi.spyOn(creationProjectApi, 'getCreation').mockImplementation(async sessionId => ({
    brief: { session_id: sessionId, brief_id: `brief-${sessionId}`, revision: 0,
      content: emptyBriefContent(), created_at: '', updated_at: '' }, flow: null,
  }));
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('Unexpected service request')));
});
afterEach(() => { wrappers.splice(0).forEach(wrapper => wrapper.unmount()); vi.restoreAllMocks(); vi.unstubAllGlobals(); localStorage.clear(); });

describe('自然语言创作工作台', () => {
  it('空状态显示创作与画布双入口，默认使用生成模式', async () => {
    const wrapper = render(); await flushPromises();
    expect(wrapper.findAll('.workflow-card')).toHaveLength(6);
    for (const workflow of CREATION_WORKFLOWS) expect(wrapper.get(`[data-testid="workflow-${workflow.id}"]`).text()).toContain(workflow.title);
    expect(wrapper.find('[data-testid="inline-agent"]').exists()).toBe(true);
    expect(wrapper.get('[data-testid="creation-start"]').attributes('style') || '').not.toContain('display: none');
    expect(wrapper.get('[data-testid="creation-conversation"]').attributes('style')).toContain('display: none');
    expect(wrapper.get('[data-testid="creation-mode-generate"]').attributes('aria-selected')).toBe('true');
    expect(wrapper.get('.composer-footer').text()).toContain('Ctrl + Enter');
    expect(wrapper.get('[data-testid="creation-model-status"]').text()).toContain('配置模型');
    expect(wrapper.get('[data-testid="creation-purpose"]').element).toHaveProperty('value', 'agent');
  });
  it('图片用途按 image 能力启用，无对话配置时仍可准备图片', async () => {
    vi.mocked(apiClient.getModelHub).mockResolvedValue({
      providers: [{ id: 'book-images', name: '图片通道', base_url: 'https://images.invalid/v1', protocol: 'openai',
        api_key_set: true, models: [{ id: 'cover-image', kinds: ['image'] }] }],
      assignments: { image: { provider: 'book-images', model: 'cover-image' } },
      protocols: [{ id: 'openai', label: 'OpenAI', hint: '', uses: ['image', 'chat'], list_models: false, base_example: '' }],
      uses: [], presets: {},
    });
    vi.spyOn(legacyApi, 'creationGenerationCapability').mockResolvedValue({ use: 'image', ready: true,
      provider_id: 'book-images', model_id: 'cover-image', provider_signature: 'a'.repeat(64),
      capability_token: 'fixture-token', expires_at: 9999999999, sizes: ['1024x1024'], count_max: 8 });
    const submitGeneration = vi.spyOn(legacyApi, 'submitCreationGeneration');
    const wrapper = render(); await flushPromises();
    await wrapper.get('[data-testid="creation-prompt"]').setValue('生成封面阅读场景');
    await wrapper.get('[data-testid="creation-purpose"]').setValue('image'); await flushPromises();
    expect(wrapper.get('[data-testid="creation-generation-panel"]').attributes('data-use')).toBe('image');
    expect(wrapper.get('[data-testid="start-creation"]').attributes('disabled')).toBeUndefined();
    expect(wrapper.get('[data-testid="creation-preferences"]').attributes('style')).toContain('display: none');
    expect(submitAgent).not.toHaveBeenCalled();
    expect(submitGeneration).not.toHaveBeenCalled();
    await wrapper.get('[data-testid="creation-purpose"]').setValue('agent'); await flushPromises();
    expect(wrapper.get('[data-testid="creation-prompt"]').element).toHaveProperty('value', '生成封面阅读场景');
  });
  it('运维快照来自 ModelHub 且显示绑定状态与实际连接语义', async () => {
    vi.mocked(apiClient.getModelHub).mockResolvedValue({
      providers: [{ id: 'local-chat', name: '本机助手', base_url: 'https://private.invalid', protocol: 'openai',
        api_key_set: true, api_key_masked: 'sk-private', api_key: 'secret-value', models: [{ id: 'gpt-5', kinds: ['chat'] }] }],
      assignments: { chat: { provider: 'local-chat', model: 'gpt-5' } },
      uses: [], protocols: [{ id: 'openai', label: 'OpenAI', hint: '', uses: ['chat'], list_models: true, base_example: '' }], presets: {},
    });
    const wrapper = render(); await flushPromises();
    expect(apiClient.getModelHub).toHaveBeenCalledTimes(1);
    expect(wrapper.get('[data-testid="model-use-chat"]').text()).toContain('已配置');
    expect(wrapper.get('[data-testid="model-use-chat"]').text()).toContain('gpt-5');
    expect(wrapper.get('[data-testid="model-use-vision"]').text()).toContain('待配置');
    expect(wrapper.text()).not.toContain('private.invalid');
    expect(wrapper.text()).not.toContain('secret-value');
    expect(wrapper.text()).toContain('以实际调用返回为准');
  });
  it('运维 ModelHub 加载失败可重试并返回模型设置', async () => {
    vi.mocked(apiClient.getModelHub).mockRejectedValueOnce(new Error('配置读取失败'))
      .mockResolvedValueOnce({ providers: [], assignments: {}, uses: [], protocols: [], presets: {} });
    const wrapper = render(); await flushPromises();
    expect(wrapper.get('[data-testid="model-hub-error"]').text()).toContain('配置读取失败');
    await wrapper.get('[data-testid="open-model-settings"]').trigger('click');
    expect(useAppStore().currentView).toBe('settings');
    useAppStore().currentView = 'creation-home';
    await wrapper.get('[data-testid="refresh-model-hub"]').trigger('click'); await flushPromises();
    expect(wrapper.find('[data-testid="model-hub-error"]').exists()).toBe(false);
  });
  it('空会话参考槽转到当前 Agent 素材路径', async () => {
    const wrapper = render(); await flushPromises();
    expect(wrapper.get('[data-testid="creation-reference-slot"]').text()).toContain('读取素材');
    await wrapper.get('[data-testid="creation-reference-read-materials"]').trigger('click'); await flushPromises();
    expect(useCreationHandoffStore().conversationOpen).toBe(true);
    expect(focusMaterials).toHaveBeenCalledTimes(1);
    expect(submitAgent).not.toHaveBeenCalled();
    expect(useAgentSessionStore().sessionId).toBe('');
  });
  it('生成与画布入口切换保持同一创作页，空画布可返回生成', async () => {
    const wrapper = render(); await flushPromises();
    const handoff = useCreationHandoffStore();
    handoff.setHomeDraft('保留在同一工作台的图书创作目标');
    await wrapper.get('[data-testid="creation-mode-canvas"]').trigger('click');
    expect(wrapper.findAll('[data-testid="creation-mode-panel-canvas"]')).toHaveLength(1);
    expect(wrapper.get('[data-testid="canvas-empty-state"]').text()).toContain('先定一个创作目标');
    expect(useAppStore().currentView).toBe('creation-home');
    expect(handoff.homeDraft).toContain('保留在同一工作台');
    await wrapper.get('[data-testid="canvas-back-to-generate"]').trigger('click');
    expect(wrapper.findAll('[data-testid="creation-mode-panel-generate"]')).toHaveLength(1);
    expect((wrapper.get('[data-testid="creation-prompt"]').element as HTMLTextAreaElement).value).toContain('保留在同一工作台');
  });
  it('画布模式刷新恢复，旧草稿保持可读', async () => {
    const wrapper = render();
    const handoff = useCreationHandoffStore();
    handoff.setHomeDraft('保留的短视频目标');
    await wrapper.get('[data-testid="creation-mode-canvas"]').trigger('click');
    setActivePinia(createPinia());
    const restored = useCreationHandoffStore();
    expect(restored.creationMode).toBe('canvas');
    expect(restored.homeDraft).toBe('保留的短视频目标');
  });
  it('画布节点映射当前会话的素材、方案和待确认状态', async () => {
    const session = useAgentSessionStore();
    session.sessionId = 'S-canvas';
    session.snapshot = { session: { session_id: 'S-canvas', workspace: 'agent', state: 'idle', title: '图书开箱',
        material_root: '', output_dir: '', plan_revision: 4, asset_manifest_revision: 1, last_run_id: '' },
      manifest: { revision: 1, assets: [{ asset_id: 'asset-1', name: '书本.mp4', path: 'D:/书本.mp4' }], errors: [] },
      plan: { plan_id: 'P-canvas', session_id: 'S-canvas', revision: 4, mode: 'shots', options: {},
        shots: [{ index: 0, asset_id: 'asset-1', source_start_seconds: 0, source_end_seconds: 10,
          timeline_start_seconds: 0, timeline_end_seconds: 10 }], unsupported: [] },
      pending_confirmations: [{ confirmation_id: 'C-canvas' }], active_run_id: '', tools: [], events_seq: 0 } as any;
    const wrapper = render(); await flushPromises();
    await wrapper.get('[data-testid="creation-mode-canvas"]').trigger('click');
    expect(wrapper.get('[data-testid="canvas-current-project"]').text()).toContain('图书开箱');
    expect(wrapper.get('[data-canvas-stage="assets"]').text()).toContain('1 项');
    expect(wrapper.get('[data-canvas-stage="plan"]').text()).toContain('v4 · 1 镜');
    expect(wrapper.get('[data-canvas-stage="review"]').text()).toContain('1 项待确认');
    await wrapper.get('[data-testid="canvas-stage-open-assets"]').trigger('click');
    expect(useAppStore().currentView).toBe('assets');
  });
  it('画布作品节点进入当前项目详情视图', async () => {
    const session = useAgentSessionStore();
    session.sessionId = 'S-canvas-detail';
    session.snapshot = { session: { session_id: 'S-canvas-detail', workspace: 'agent', state: 'idle',
      material_root: '', output_dir: '', plan_revision: 0, asset_manifest_revision: 0, last_run_id: '' },
      manifest: { revision: 0, assets: [], errors: [] }, plan: null,
      pending_confirmations: [], active_run_id: '', tools: [], events_seq: 0 } as any;
    const openProjectDetails = vi.spyOn(useProjectSpaceStore(), 'open').mockImplementation(async () => {
      useProjectSpaceStore().selected = { session_id: 'S-canvas-detail' } as any;
    });
    const wrapper = render(); await flushPromises();
    await wrapper.get('[data-testid="creation-mode-canvas"]').trigger('click');
    await wrapper.get('[data-testid="canvas-open-current-project"]').trigger('click');
    expect(openProjectDetails).toHaveBeenCalledWith('S-canvas-detail');
    expect(useAppStore().currentView).toBe('projects');
  });
  it('当前创作显示真实工具步骤，并将待确认入口标清楚', async () => {
    const session = useAgentSessionStore();
    session.events = [{
      session_id: 'session-1', run_id: 'run-1', seq: 1, timestamp: new Date().toISOString(),
      type: 'tool_started', payload: { tool_call_id: 'call-1', tool: 'scan_materials', label: '读取素材清单' },
    }];
    session.snapshot = { pending_confirmations: [{ confirmation_id: 'confirm-1' }] } as any;
    const wrapper = render(); await flushPromises();
    expect(wrapper.get('[data-testid="latest-agent-step"]').text()).toContain('读取素材清单');
    expect(wrapper.get('[data-testid="latest-agent-step"]').text()).toContain('进行中');
    expect(wrapper.get('[data-testid="continue-session"]').text()).toContain('查看待确认');
  });
  it('存在服务端未完成操作时首页显示待处理状态', async () => {
    useAgentSessionStore().sessionId = 'S-busy';
    useAgentSessionStore().snapshot = { session: { session_id: 'S-busy', state: 'idle' }, project_busy: true } as any;
    const wrapper = render(); await flushPromises();
    expect(wrapper.get('.session-state').text()).toBe('当前创作有待完成操作');
  });
  it('发送一次直接提交内嵌对话并在成功后清首页草稿，页面不跳转', async () => {
    const stage = vi.spyOn(useCreationHandoffStore(), 'stagePrompt'); const wrapper = render();
    await wrapper.get('[data-testid="creation-prompt"]').setValue('  做三条图书带货视频  '); await wrapper.get('form').trigger('submit'); await flushPromises();
    expect(submitAgent).toHaveBeenCalledTimes(1); expect(submitAgent).toHaveBeenCalledWith('做三条图书带货视频');
    expect(stage).not.toHaveBeenCalled(); expect(useAppStore().currentView).toBe('creation-home'); expect(useCreationHandoffStore().homeDraft).toBe('');
    expect((wrapper.get('[data-testid="creation-conversation"]').attributes('style') || '')).not.toContain('display: none');
    expect(wrapper.get('[data-testid="creation-start"]').attributes('style')).toContain('display: none');
  });
  it('连续提交只发送一次，失败保留草稿', async () => {
    let finish!: (sent: boolean) => void; submitAgent.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    const wrapper = render(); await wrapper.get('[data-testid="creation-prompt"]').setValue('保留创作需求'); await wrapper.get('form').trigger('submit'); await wrapper.get('form').trigger('submit');
    expect(submitAgent).toHaveBeenCalledTimes(1); finish(false); await flushPromises(); expect(useCreationHandoffStore().homeDraft).toBe('保留创作需求');
  });
  it('参考片修改先保存档案，发送前保留原创作要求', async () => {
    const session = useAgentSessionStore(); session.sessionId = 'S-reference';
    session.snapshot = { session: { session_id: 'S-reference', workspace: 'agent', state: 'idle',
      material_root: '', output_dir: '', plan_revision: 0, asset_manifest_revision: 1, last_run_id: '' },
      manifest: { revision: 1, assets: [{ asset_id: 'V-reference', name: '参考片.mp4', path: 'D:/参考片.mp4' }], errors: [] },
      plan: null, pending_confirmations: [], active_run_id: '', tools: [], events_seq: 0 } as any;
    const wrapper = render(); await flushPromises();
    const reference = wrapper.get('[data-testid="creation-reference-select"]');
    expect((reference.element as HTMLSelectElement).disabled).toBe(false);
    await reference.setValue('V-reference');
    await wrapper.get('[data-testid="creation-prompt"]').setValue('复刻书本讲解镜头并保留事实');
    await wrapper.get('form').trigger('submit'); await flushPromises();
    expect(wrapper.get('[data-testid="creation-start-error"]').text()).toContain('参考视频草稿尚未保存');
    expect(wrapper.find('[data-testid="creation-brief-form"]').exists()).toBe(true);
    expect(submitAgent).not.toHaveBeenCalled();
    expect(useCreationHandoffStore().homeDraft).toBe('复刻书本讲解镜头并保留事实');
    expect(useCreationHandoffStore().conversationOpen).toBe(false);
  });
  it('档案读取失败时保留首页草稿，重试成功后才发送', async () => {
    const session = useAgentSessionStore(); session.sessionId = 'S-read-failed';
    vi.mocked(creationProjectApi.getCreation).mockRejectedValueOnce(new Error('档案接口离线'));
    const wrapper = render(); await flushPromises();
    await wrapper.get('[data-testid="creation-prompt"]').setValue('保留待发送的图书需求');
    await wrapper.get('form').trigger('submit'); await flushPromises();
    expect(submitAgent).not.toHaveBeenCalled();
    expect(wrapper.get('[data-testid="creation-start-error"]').text()).toContain('项目档案尚未读取完成');
    expect(useCreationHandoffStore().homeDraft).toBe('保留待发送的图书需求');
    await wrapper.get('[data-testid="reload-creation"]').trigger('click'); await flushPromises();
    await wrapper.get('form').trigger('submit'); await flushPromises();
    expect(submitAgent).toHaveBeenCalledWith('保留待发送的图书需求');
  });
  it('发送抛错后返回创作起点仍保留原稿', async () => {
    submitAgent.mockRejectedValueOnce(new Error('连接已中断')); const wrapper = render(); await wrapper.get('[data-testid="creation-prompt"]').setValue('待发送需求'); await wrapper.get('form').trigger('submit'); await flushPromises();
    expect(wrapper.get('[data-testid="creation-submit-error"]').text()).toBe('连接已中断'); await wrapper.get('[data-testid="back-to-creation-start"]').trigger('click'); expect(wrapper.get('[data-testid="creation-prompt"]').element).toHaveProperty('value', '待发送需求');
  });
  it('自由创作原位展开，继续入口保留当前页面', async () => {
    const wrapper = render(); await wrapper.get('[data-testid="workflow-free"]').trigger('click'); expect(useAppStore().currentView).toBe('creation-home'); expect(useCreationHandoffStore().conversationOpen).toBe(true);
    await wrapper.get('[data-testid="back-to-creation-start"]').trigger('click'); await wrapper.get('[data-testid="continue-session"]').trigger('click'); expect(useCreationHandoffStore().conversationOpen).toBe(true); expect(useAppStore().currentView).toBe('creation-home');
  });
  it.each(['mix', 'replicate'] as const)('%s 保留专业配置页面入口', async id => { const wrapper = render(); await wrapper.get(`[data-testid="workflow-${id}"]`).trigger('click'); expect(useAppStore().currentView).toBe(CREATION_WORKFLOWS.find(item => item.id === id)!.targetView); });
  it('准备流程只预填需求并在原位打开对话', async () => { const wrapper = render(); await wrapper.get('[data-testid="workflow-refine"]').trigger('click'); await wrapper.get('[data-testid="stage-workflow-prompt"]').trigger('click'); expect(useCreationHandoffStore().conversationOpen).toBe(true); expect(useCreationHandoffStore().pendingPrompt).toContain('真人精剪'); expect(useAppStore().currentView).toBe('creation-home'); });
  it('首屏可粘贴素材目录，选择失败显示错误并保留路径', async () => {
    vi.spyOn(desktopBridge, 'pickDirectory').mockRejectedValueOnce(new Error('目录选择器未就绪'));
    const wrapper = render(); await wrapper.get('[data-testid="creation-material-root"]').setValue('D:/图书素材');
    await wrapper.get('[data-testid="creation-pick-material-root"]').trigger('click'); await flushPromises();
    expect(wrapper.get('[data-testid="creation-start-error"]').text()).toContain('目录选择器未就绪');
    expect(useCreationHandoffStore().materialRoot).toBe('D:/图书素材'); expect(submitAgent).not.toHaveBeenCalled();
  });
  it('素材与创作偏好刷新恢复，默认偏好继续兼容旧草稿格式', async () => {
    const wrapper = render(); await wrapper.get('[data-testid="creation-material-root"]').setValue('D:/图书素材');
    await wrapper.get('[data-testid="creation-aspect-ratio"]').setValue('16:9'); await wrapper.get('[data-testid="creation-target-duration"]').setValue('2');
    await wrapper.get('[data-testid="creation-research"]').setValue(true);
    setActivePinia(createPinia()); const restored = useCreationHandoffStore();
    expect(restored.materialRoot).toBe('D:/图书素材'); expect(restored.aspectRatio).toBe('16:9'); expect(restored.targetDuration).toBe('2'); expect(restored.researchWeb).toBe(true);
  });
  it('首页非法时长在展开创作前拦截，保留需求且不建立会话', async () => {
    const create = vi.spyOn(agentSessionApi, 'createSession'); const wrapper = render();
    await wrapper.get('[data-testid="creation-prompt"]').setValue('保留这条需求');
    await wrapper.get('[data-testid="creation-target-duration"]').setValue('-1'); await wrapper.get('form').trigger('submit'); await flushPromises();
    expect(wrapper.get('[data-testid="creation-start-error"]').text()).toContain('目标时长须为正数秒');
    expect(useCreationHandoffStore().conversationOpen).toBe(false); expect(useCreationHandoffStore().homeDraft).toBe('保留这条需求');
    expect(create).not.toHaveBeenCalled(); expect(submitAgent).not.toHaveBeenCalled();
  });
  it.each([['assets', 'assets'], ['tasks', 'tasks'], ['projects', 'projects'], ['settings', 'settings']])('%s 快捷入口继续可用', async (entry, view) => {
    const testId = entry === 'projects' ? 'open-project-space' : `open-${entry}`;
    const wrapper = render(); await wrapper.get(`[data-testid="${testId}"]`).trigger('click'); expect(useAppStore().currentView).toBe(view);
  });
  it.each(['drama', 'avatar', 'refine'])('%s 显示准备条件与四步流程', async id => {
    const wrapper = render(); await wrapper.get(`[data-testid="workflow-${id}"]`).trigger('click'); const details = wrapper.get('[data-testid="workflow-details"]');
    const workflow = CREATION_WORKFLOWS.find(item => item.id === id)!;
    for (const requirement of workflow.requirements) expect(details.text()).toContain(requirement);
    expect(details.findAll('ol li')).toHaveLength(4); expect(submitAgent).not.toHaveBeenCalled();
  });
  it('口播配音从首页直达文稿与配音工作区', async () => {
    const wrapper = render();
    const avatar = wrapper.get('[data-testid="workflow-avatar"]');
    await avatar.trigger('click');
    expect(avatar.get('.status-badge').text()).toBe('文稿与配音可用');
    await wrapper.get('[data-testid="open-speech-workspace"]').trigger('click');
    await flushPromises();
    expect(useCreationHandoffStore().conversationOpen).toBe(true);
    expect(openSpeechWorkspace).toHaveBeenCalledTimes(1);
    expect(useAppStore().currentView).toBe('creation-home');
  });
});
