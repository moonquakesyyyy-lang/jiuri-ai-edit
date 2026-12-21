// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount, shallowMount, type VueWrapper } from '@vue/test-utils';
import { nextTick } from 'vue';
import { createPinia, setActivePinia } from 'pinia';
import ProjectCreationPanel from '../components/agent/ProjectCreationPanel.vue';
import AgentReferenceWorkspace from '../components/replicate/AgentReferenceWorkspace.vue';
import { useAgentSessionStore } from '../stores/agent-session-store';
import { useReplicateStore } from '../stores/replicate-store';
import { useAnalysisStore } from '../stores/analysis-store';
import { ApiError } from '../services/api-client';
import {
  CreationContinueError, emptyBriefContent, normalizeFlow,
  type CreationBrief, type CreationBriefContent, type CreationFlow,
} from '../services/creation-project-api';
import { apiClient } from '../services/api-client';
import { readWorkspaceDraft, writeWorkspaceDraft } from '../utils/workspace-drafts';

const api = vi.hoisted(() => ({
  getCreation: vi.fn(),
  saveBrief: vi.fn(),
  continueCreation: vi.fn(),
  createReferencePlan: vi.fn(),
}));

vi.mock('../services/creation-project-api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../services/creation-project-api')>();
  return { ...actual, creationProjectApi: api };
});

const wrappers: VueWrapper[] = [];
const detachedNodes: HTMLElement[] = [];

const videoAssets = [
  { asset_id: 'V1', name: '书本开场.mp4', path: '/assets/书本开场.mp4' },
  { asset_id: 'V2', name: '翻页特写.mov', path: '/assets/翻页特写.mov' },
  { asset_id: 'IMG', name: '封面.jpg', path: '/assets/封面.jpg' },
];

function createReferenceTarget(): HTMLElement {
  const target = document.createElement('div');
  target.dataset.testid = 'creation-reference-target';
  document.body.appendChild(target);
  detachedNodes.push(target);
  return target;
}

function createMountedHost(): HTMLElement {
  const host = document.createElement('div');
  document.body.appendChild(host);
  detachedNodes.push(host);
  return host;
}

function content(overrides: Partial<CreationBriefContent> = {}): CreationBriefContent {
  return { ...emptyBriefContent(), objective: '用图书素材做 3 条短视频', ...overrides };
}

function brief(overrides: Partial<CreationBrief> = {}): CreationBrief {
  return {
    session_id: 'S1',
    brief_id: 'B1',
    revision: 1,
    content: content(),
    created_at: '',
    updated_at: '',
    ...overrides,
  };
}

function flow(overrides: Record<string, unknown> = {}): CreationFlow {
  return normalizeFlow({
    session_id: 'S1',
    source_version: 'a'.repeat(64),
    workflow: 'mix',
    state: 'ready',
    steps: [
      { id: 'requirements', label: '创作需求', state: 'complete', detail: '已保存档案' },
      { id: 'materials', label: '素材', state: 'ready', detail: '等待检查素材' },
      { id: 'plan', label: '方案', state: 'pending', detail: '' },
      { id: 'preview', label: '预览', state: 'pending', detail: '' },
      { id: 'render', label: '制作', state: 'pending', detail: '' },
    ],
    next_action: { kind: 'inspect_materials', label: '检查素材', enabled: true },
    pending_confirmation_ids: [],
    brief_revision: 1,
    plan_revision: 0,
    manifest_revision: 0,
    ...overrides,
  })!;
}

interface PanelProps {
  active?: boolean;
  compact?: boolean;
  referenceTarget?: HTMLElement | null;
}

function renderPanel(props: PanelProps = { active: true }, attachTo?: HTMLElement) {
  const wrapper = mount(ProjectCreationPanel, {
    props: props as never,
    ...(attachTo ? { attachTo } : {}),
    ...(props.referenceTarget ? {
      global: {
        config: {
          warnHandler: (message: string) => {
            if (!message.includes('prop "referenceTarget"')) console.warn(message);
          },
        },
      },
    } : {}),
  });
  wrappers.push(wrapper);
  return wrapper;
}

function sessionSnapshot(overrides: Record<string, unknown> = {}) {
  return {
    session: {
      session_id: 'S1', workspace: 'agent', state: 'idle', material_root: '', output_dir: '',
      plan_revision: 0, asset_manifest_revision: 0, last_run_id: '',
    },
    manifest: { revision: 0, assets: [], errors: [] },
    plan: null,
    pending_confirmations: [],
    tools: [],
    active_run_id: '',
    events_seq: 0,
    ...overrides,
  } as any;
}

async function renderLoaded(
  flowValue: unknown = flow(),
  briefValue: unknown = brief(),
  props: PanelProps = {},
  attachTo?: HTMLElement,
) {
  api.getCreation.mockResolvedValue({ brief: briefValue, flow: flowValue });
  const wrapper = renderPanel({ active: true, ...props }, attachTo);
  await flushPromises();
  return wrapper;
}

function setManifest(assets: Array<{ asset_id: string; name: string; path: string }>) {
  useAgentSessionStore().snapshot = sessionSnapshot({
    manifest: { revision: 1, assets, errors: [] },
  });
}

function referenceSelect(target: HTMLElement): HTMLSelectElement {
  const select = target.querySelector<HTMLSelectElement>('[data-testid="creation-reference-select"]');
  if (!select) throw new Error('参考视频下拉未挂载到目标槽');
  return select;
}

async function chooseReference(target: HTMLElement, value: string) {
  const select = referenceSelect(target);
  select.value = value;
  select.dispatchEvent(new Event('change'));
  await nextTick();
}

beforeEach(() => {
  setActivePinia(createPinia());
  const store = useAgentSessionStore();
  store.sessionId = 'S1';
  vi.spyOn(store, 'refresh').mockResolvedValue();
  vi.spyOn(store, 'backfill').mockResolvedValue();
  api.getCreation.mockResolvedValue({ brief: brief(), flow: flow() });
  api.saveBrief.mockImplementation(async (_sid: string, body: { content: CreationBriefContent; base_revision: number }) =>
    brief({ revision: body.base_revision + 1, content: body.content }));
  api.continueCreation.mockResolvedValue({ action: 'inspect_materials', flow: flow() });
  api.createReferencePlan.mockResolvedValue({ ready: true, plan: {} });
});

afterEach(() => {
  wrappers.splice(0).forEach(wrapper => wrapper.unmount());
  detachedNodes.splice(0).forEach(node => node.remove());
  vi.useRealTimers();
  vi.clearAllMocks();
  vi.restoreAllMocks();
  localStorage.clear();
});

describe('项目创作档案', () => {
  it('重启后使用服务端原请求号恢复连续推进', async () => {
    const resume = { source_version: 'b'.repeat(64), client_request_id: 'original-chain' };
    const wrapper = await renderLoaded(flow({ state: 'blocked', checkpoint_resume: resume,
      next_action: { kind: 'none', label: '等待核查', enabled: false } }));
    expect(wrapper.get('[data-testid="flow-advance"]').text()).toContain('恢复');
    await wrapper.get('[data-testid="flow-advance"]').trigger('click');
    await flushPromises();
    expect(api.continueCreation).toHaveBeenCalledWith('S1', resume, true);
  });

  it('连续推进请求沿用版本并停在返回确认处', async () => {
    api.continueCreation.mockResolvedValue({ action: 'preview', actions: ['propose_plan', 'preview'], stop_reason: 'checkpoint',
      flow: flow({ state: 'waiting_confirmation', next_action: { kind: 'confirm', label: '核对待确认操作', enabled: true } }) });
    const wrapper = await renderLoaded();
    await wrapper.get('[data-testid="flow-advance"]').trigger('click');
    await flushPromises();
    expect(api.continueCreation).toHaveBeenCalledWith('S1', {
      source_version: 'a'.repeat(64), client_request_id: expect.any(String),
    }, true);
    expect(wrapper.find('[data-testid="flow-advance"]').exists()).toBe(false);
    expect(wrapper.get('[data-testid="flow-next-action"]').text()).toContain('核对待确认');
  });

  it('流程进度展示服务端步骤完成数与当前下一动作，保留步骤 testid', async () => {
    const wrapper = await renderLoaded();
    expect(wrapper.get('[data-testid="flow-progress-count"]').text()).toBe('1 / 5 步已完成');
    expect(wrapper.get('[data-testid="flow-progress-current"]').text()).toContain('素材');
    expect(wrapper.get('[data-testid="flow-progress-next"]').text()).toBe('下一步：检查素材');
    expect(wrapper.find('[data-testid="flow-step-requirements"]').exists()).toBe(true);
    expect(wrapper.find('[data-testid="flow-step-state-requirements"]').text()).toBe('完成');
  });

  it('保存目标、数量、时长与画幅，使用当前档案版本', async () => {
    const wrapper = await renderLoaded();
    await wrapper.get('[data-testid="brief-title"]').setValue('三年级数学绘本');
    await wrapper.get('[data-testid="brief-objective"]').setValue('做 5 条 30 秒竖屏带货视频，突出年级');
    await wrapper.get('[data-testid="brief-output-count"]').setValue('5');
    await wrapper.get('[data-testid="brief-duration"]').setValue('30');
    await wrapper.get('[data-testid="brief-aspect-ratio"]').setValue('9:16');
    await wrapper.get('[data-testid="creation-brief-form"]').trigger('submit');
    await flushPromises();

    expect(api.saveBrief).toHaveBeenCalledTimes(1);
    const [sid, body] = api.saveBrief.mock.calls[0];
    expect(sid).toBe('S1');
    expect(body.base_revision).toBe(1);
    expect(body.content).toMatchObject({
      objective: '做 5 条 30 秒竖屏带货视频，突出年级',
      title: '三年级数学绘本',
      output_count: 5,
      target_duration_seconds: 30,
      aspect_ratio: '9:16',
    });
    expect(body.client_request_id).toMatch(/[0-9a-f-]{20,}/i);
    expect(wrapper.get('[data-testid="creation-brief-summary"]').text()).toContain('档案 v2');
  });

  it('初次保存后重新读取流程，不再停在 save_brief', async () => {
    api.getCreation.mockReset();
    api.getCreation
      .mockResolvedValueOnce({
        brief: brief({ revision: 0, content: content({ objective: '' }) }),
        flow: flow({ next_action: { kind: 'save_brief', label: '完善并保存档案', enabled: true } }),
      })
      .mockResolvedValue({
        brief: brief({ revision: 1 }),
        flow: flow({ next_action: { kind: 'inspect_materials', label: '检查素材', enabled: true } }),
      });
    const wrapper = renderPanel();
    await flushPromises();
    expect(wrapper.get('[data-testid="flow-next-action"]').text()).toContain('完善并保存档案');

    await wrapper.get('[data-testid="brief-objective"]').setValue('保存后继续检查素材');
    await wrapper.get('[data-testid="creation-brief-form"]').trigger('submit');
    await flushPromises();

    expect(api.getCreation).toHaveBeenCalledTimes(2);
    expect(wrapper.get('[data-testid="flow-next-action"]').text()).toContain('检查素材');
  });

  it('版本冲突保留本地草稿，载入最新后才覆盖', async () => {
    api.saveBrief.mockRejectedValue(new ApiError('档案版本冲突', 409, 'E_CONFLICT'));
    const wrapper = await renderLoaded();
    await wrapper.get('[data-testid="brief-objective"]').setValue('本地尚未保存的目标');
    await wrapper.get('[data-testid="creation-brief-form"]').trigger('submit');
    await flushPromises();

    expect(wrapper.get('[data-testid="brief-conflict"]').text()).toContain('版本冲突');
    expect((wrapper.get('[data-testid="brief-objective"]').element as HTMLTextAreaElement).value)
      .toBe('本地尚未保存的目标');

    api.getCreation.mockResolvedValue({
      brief: brief({ revision: 2, content: content({ objective: '服务端最新目标' }) }),
      flow: flow({ brief_revision: 2 }),
    });
    await wrapper.get('[data-testid="load-latest-brief"]').trigger('click');
    await flushPromises();
    expect((wrapper.get('[data-testid="brief-objective"]').element as HTMLTextAreaElement).value)
      .toBe('服务端最新目标');
    expect(wrapper.find('[data-testid="brief-conflict"]').exists()).toBe(false);
  });

  it('切换会话不串草稿，切回后恢复原会话草稿', async () => {
    const wrapper = await renderLoaded(flow(), brief({ content: content({ objective: 'S1 已保存目标' }) }));
    await wrapper.get('[data-testid="brief-objective"]').setValue('S1 本地草稿');

    api.getCreation.mockResolvedValue({
      brief: brief({ session_id: 'S2', content: content({ objective: 'S2 目标' }) }),
      flow: flow({ session_id: 'S2' }),
    });
    useAgentSessionStore().sessionId = 'S2';
    await nextTick();
    await flushPromises();
    expect((wrapper.get('[data-testid="brief-objective"]').element as HTMLTextAreaElement).value).toBe('S2 目标');

    api.getCreation.mockResolvedValue({
      brief: brief({ content: content({ objective: 'S1 已保存目标' }) }),
      flow: flow(),
    });
    useAgentSessionStore().sessionId = 'S1';
    await nextTick();
    await flushPromises();
    expect((wrapper.get('[data-testid="brief-objective"]').element as HTMLTextAreaElement).value).toBe('S1 本地草稿');
  });

  it('组件重建后仍按会话恢复未保存草稿', async () => {
    const first = await renderLoaded();
    await first.get('[data-testid="brief-title"]').setValue('跨重建草稿');
    first.unmount();
    wrappers.splice(wrappers.indexOf(first), 1);

    const second = renderPanel();
    await flushPromises();
    expect((second.get('[data-testid="brief-title"]').element as HTMLInputElement).value).toBe('跨重建草稿');
  });

  it('失败重试沿用同一请求号，成功后换新请求号', async () => {
    api.saveBrief
      .mockRejectedValueOnce(new Error('网络断开'))
      .mockResolvedValueOnce(brief({ revision: 2 }));
    const wrapper = await renderLoaded();
    await wrapper.get('[data-testid="brief-objective"]').setValue('重试同一请求');

    await wrapper.get('[data-testid="creation-brief-form"]').trigger('submit');
    await flushPromises();
    await wrapper.get('[data-testid="creation-brief-form"]').trigger('submit');
    await flushPromises();

    expect(api.saveBrief).toHaveBeenCalledTimes(2);
    expect(api.saveBrief.mock.calls[0][1].client_request_id)
      .toBe(api.saveBrief.mock.calls[1][1].client_request_id);

    await wrapper.get('[data-testid="brief-objective"]').setValue('再改一次');
    await wrapper.get('[data-testid="creation-brief-form"]').trigger('submit');
    await flushPromises();
    expect(api.saveBrief.mock.calls[2][1].client_request_id)
      .not.toBe(api.saveBrief.mock.calls[1][1].client_request_id);
  });

  it('无会话时只提示开始创作，不自动创建会话', async () => {
    useAgentSessionStore().sessionId = '';
    const wrapper = renderPanel();
    await flushPromises();
    expect(wrapper.get('[data-testid="creation-no-session"]').text()).toBe('开始创作后可保存项目档案');
    expect(api.getCreation).not.toHaveBeenCalled();
    expect(wrapper.find('[data-testid="creation-brief-form"]').exists()).toBe(false);
  });

  it('待确认项禁用保存，确认按钮仍可定位', async () => {
    const wrapper = await renderLoaded(flow({
      state: 'waiting_confirmation',
      next_action: { kind: 'confirm', label: '核对确认项', enabled: true },
      pending_confirmation_ids: ['C1'],
    }));
    expect(wrapper.get('[data-testid="save-brief"]').attributes('disabled')).toBeDefined();
    expect(wrapper.get('[data-testid="flow-next-action"]').attributes('disabled')).toBeUndefined();

    await wrapper.get('[data-testid="flow-next-action"]').trigger('click');
    expect(wrapper.emitted('focus-confirmations')).toEqual([[]]);
    expect(api.continueCreation).not.toHaveBeenCalled();
  });

  it('project_busy 单独禁用保存', async () => {
    useAgentSessionStore().snapshot = sessionSnapshot({ project_busy: true });
    const wrapper = await renderLoaded();
    expect(wrapper.get('[data-testid="save-brief"]').attributes('disabled')).toBeDefined();
  });

  it('旧会话加载未返回时切换会话，新会话仍能完成读取', async () => {
    let resolveS1: (value: unknown) => void = () => {};
    api.getCreation.mockImplementation((sid: string) => {
      if (sid === 'S1') return new Promise(resolve => { resolveS1 = resolve; });
      return Promise.resolve({
        brief: brief({ session_id: 'S2', content: content({ objective: 'S2 新目标' }) }),
        flow: flow({ session_id: 'S2' }),
      });
    });
    const wrapper = renderPanel();
    await nextTick();
    useAgentSessionStore().sessionId = 'S2';
    await nextTick();
    await flushPromises();

    expect(api.getCreation).toHaveBeenCalledWith('S2');
    expect((wrapper.get('[data-testid="brief-objective"]').element as HTMLTextAreaElement).value).toBe('S2 新目标');

    resolveS1({
      brief: brief({ content: content({ objective: 'S1 迟到响应' }) }),
      flow: flow(),
    });
    await flushPromises();
    expect((wrapper.get('[data-testid="brief-objective"]').element as HTMLTextAreaElement).value).toBe('S2 新目标');
  });

  it('仅 unified 草稿记录在刷新后仍完整恢复', async () => {
    writeWorkspaceDraft({
      scope: 'S1', document: 'creation-brief', baseRevision: 1,
      baseline: JSON.stringify(content({ objective: '服务端旧目标' })),
      content: content({ title: '统一草稿标题', objective: '仅 unified 的本地目标' }),
      pendingRequest: null,
    });
    const wrapper = await renderLoaded(flow(), brief({ content: content({ objective: '服务端旧目标' }) }));
    expect((wrapper.get('[data-testid="brief-title"]').element as HTMLInputElement).value).toBe('统一草稿标题');
    expect((wrapper.get('[data-testid="brief-objective"]').element as HTMLTextAreaElement).value).toBe('仅 unified 的本地目标');
    expect(wrapper.get('[data-testid="creation-brief-summary"]').text()).toBe('草稿未保存');
  });

  it('仅 unified 草稿在成功保存后清理', async () => {
    writeWorkspaceDraft({
      scope: 'S1', document: 'creation-brief', baseRevision: 1,
      baseline: JSON.stringify(content({ objective: '服务端旧目标' })),
      content: content({ objective: '待保存的统一草稿' }),
      pendingRequest: null,
    });
    const wrapper = await renderLoaded(flow(), brief({ content: content({ objective: '服务端旧目标' }) }));
    await wrapper.get('[data-testid="creation-brief-form"]').trigger('submit');
    await flushPromises();
    expect(api.saveBrief).toHaveBeenCalledTimes(1);
    expect(readWorkspaceDraft('S1', 'creation-brief').draft).toBeNull();
  });

  it('旧版写入失败仍保存 unified，并保留当前输入和错误提示', async () => {
    const wrapper = await renderLoaded();
    const setItem = vi.spyOn(localStorage, 'setItem').mockImplementationOnce(() => {
      throw new Error('quota exceeded');
    });
    await wrapper.get('[data-testid="brief-objective"]').setValue('存储失败仍保留的目标');
    await nextTick();
    expect((wrapper.get('[data-testid="brief-objective"]').element as HTMLTextAreaElement).value)
      .toBe('存储失败仍保留的目标');
    expect(readWorkspaceDraft<CreationBriefContent>('S1', 'creation-brief').draft?.content.objective)
      .toBe('存储失败仍保留的目标');
    expect(wrapper.get('[data-testid="brief-storage-notice"]').text()).toContain('旧版创作档案保存失败');
    expect(wrapper.find('[data-testid="creation-brief-storage-retry"]').exists()).toBe(true);
    expect(setItem).toHaveBeenCalledTimes(2);

    setItem.mockRestore();
    await wrapper.get('[data-testid="creation-brief-storage-retry"]').trigger('click');
    await nextTick();
    expect(readWorkspaceDraft<CreationBriefContent>('S1', 'creation-brief').draft?.content.objective)
      .toBe('存储失败仍保留的目标');
    expect(wrapper.find('[data-testid="brief-storage-notice"]').exists()).toBe(false);
  });

  it('载入最新档案后不把服务端内容写成新的本地草稿', async () => {
    const wrapper = await renderLoaded();
    await wrapper.get('[data-testid="brief-objective"]').setValue('载入前本地草稿');
    expect(readWorkspaceDraft('S1', 'creation-brief').draft).not.toBeNull();

    api.getCreation.mockResolvedValue({
      brief: brief({ revision: 2, content: content({ objective: '服务端最新目标' }) }),
      flow: flow({ brief_revision: 2 }),
    });
    useAgentSessionStore().snapshot = sessionSnapshot({ events_seq: 1 });
    await nextTick();
    await flushPromises();
    await wrapper.get('[data-testid="load-latest-brief"]').trigger('click');
    await flushPromises();
    expect((wrapper.get('[data-testid="brief-objective"]').element as HTMLTextAreaElement).value)
      .toBe('服务端最新目标');
    expect(readWorkspaceDraft('S1', 'creation-brief').draft).toBeNull();
  });
});

describe('参考视频槽', () => {
  it('清除已保存参考片的草稿在刷新后仍通知首页待保存', async () => {
    const savedContent = content({ workflow: 'replicate', reference_asset_id: 'V1' });
    setManifest(videoAssets);
    writeWorkspaceDraft({ scope: 'S1', document: 'creation-brief', baseRevision: 1,
      baseline: JSON.stringify(savedContent), content: { ...savedContent, reference_asset_id: '' }, pendingRequest: null });
    const wrapper = await renderLoaded(flow(), brief({ content: savedContent }), { referenceTarget: createReferenceTarget() });
    expect(wrapper.emitted('reference-dirty')?.at(-1)).toEqual([true]);
    expect((wrapper.get('[data-testid="brief-reference"]').element as HTMLSelectElement).value).toBe('');
  });

  it('选回已保存的参考片解除首页草稿守卫', async () => {
    setManifest(videoAssets);
    const target = createReferenceTarget();
    const wrapper = await renderLoaded(flow(), brief({ content: content({ workflow: 'replicate', reference_asset_id: 'V1' }) }),
      { referenceTarget: target });
    await chooseReference(target, 'V2');
    expect(wrapper.emitted('reference-dirty')?.at(-1)).toEqual([true]);
    await chooseReference(target, 'V1');
    expect(wrapper.emitted('reference-dirty')?.at(-1)).toEqual([false]);
    expect(wrapper.get('[data-testid="creation-brief-summary"]').text()).toBe('档案 v1');
  });

  it('回到首页时读取在对话中保存的新档案', async () => {
    const target = createReferenceTarget();
    setManifest(videoAssets);
    const wrapper = await renderLoaded(flow(), brief(), { referenceTarget: target });
    await wrapper.setProps({ active: false });
    api.getCreation.mockResolvedValue({ flow: flow({ brief_revision: 2 }),
      brief: brief({ revision: 2, content: content({ workflow: 'replicate', reference_asset_id: 'V2' }) }) });
    await wrapper.setProps({ active: true }); await flushPromises();
    expect(referenceSelect(target).value).toBe('V2');
    expect(wrapper.get('[data-testid="creation-brief-summary"]').text()).toBe('档案 v2');
    expect(wrapper.emitted('reference-ready')?.at(-1)).toEqual([true]);
  });

  it('只列视频候选，并与原档案表单同步保存载荷', async () => {
    const target = createReferenceTarget();
    setManifest(videoAssets);
    const wrapper = await renderLoaded(flow(), brief(), { referenceTarget: target });

    const options = Array.from(referenceSelect(target).options);
    expect(options.map(option => option.value)).toEqual(['', 'V1', 'V2']);
    expect(options.some(option => option.textContent?.includes('封面.jpg'))).toBe(false);
    expect(Array.from((wrapper.get('[data-testid="brief-reference"]').element as HTMLSelectElement).options)
      .map(option => option.value)).toEqual(['', 'V1', 'V2']);

    await chooseReference(target, 'V1');
    expect((wrapper.get('[data-testid="brief-reference"]').element as HTMLSelectElement).value).toBe('V1');
    expect((wrapper.get('[data-testid="brief-workflow-replicate"]').element as HTMLInputElement).checked).toBe(true);
    expect(target.querySelector('[data-testid="creation-reference-status"]')?.textContent)
      .toContain('书本开场.mp4');

    await wrapper.get('[data-testid="creation-brief-form"]').trigger('submit');
    await flushPromises();
    expect(api.saveBrief).toHaveBeenCalledTimes(1);
    expect(api.saveBrief.mock.calls[0][1].content).toMatchObject({
      workflow: 'replicate',
      reference_asset_id: 'V1',
    });
  });

  it('清除参考选择保持当前创作方式', async () => {
    const target = createReferenceTarget();
    setManifest(videoAssets);
    const wrapper = await renderLoaded(
      flow(),
      brief({ content: content({ workflow: 'replicate', reference_asset_id: 'V1' }) }),
      { referenceTarget: target },
    );

    await chooseReference(target, '');
    expect(referenceSelect(target).value).toBe('');
    expect((wrapper.get('[data-testid="brief-workflow-replicate"]').element as HTMLInputElement).checked).toBe(true);

    await wrapper.get('[data-testid="creation-brief-form"]').trigger('submit');
    await flushPromises();
    expect(api.saveBrief.mock.calls[0][1].content).toMatchObject({
      workflow: 'replicate',
      reference_asset_id: '',
    });
  });

  it('引用缺失时标记原参考待核对并阻止保存', async () => {
    const target = createReferenceTarget();
    setManifest([videoAssets[0], videoAssets[1]]);
    const wrapper = await renderLoaded(
      flow(),
      brief({ content: content({ reference_asset_id: 'REMOVED' }) }),
      { referenceTarget: target },
    );

    expect(target.querySelector('[data-testid="creation-reference-unavailable"]')?.textContent)
      .toContain('参考视频已不在当前素材清单中');
    expect(referenceSelect(target).selectedOptions[0]?.textContent).toContain('原参考视频待核对');

    await wrapper.get('[data-testid="creation-brief-form"]').trigger('submit');
    await flushPromises();
    expect(api.saveBrief).not.toHaveBeenCalled();
    expect(wrapper.get('[data-testid="brief-error"]').text()).toContain('参考视频已不在当前素材清单中');
  });

  it('完善档案按钮打开原编辑器并聚焦目标输入', async () => {
    const target = createReferenceTarget();
    const host = createMountedHost();
    setManifest(videoAssets);
    const wrapper = await renderLoaded(
      flow(),
      brief(),
      { referenceTarget: target, compact: true },
      host,
    );
    const editor = wrapper.get('[data-testid="brief-editor"]').element as HTMLDetailsElement;
    const objective = wrapper.get('[data-testid="brief-objective"]').element as HTMLTextAreaElement;
    expect(editor.open).toBe(false);
    objective.blur();

    target.querySelector<HTMLButtonElement>('[data-testid="creation-reference-edit-brief"]')?.click();
    await nextTick();
    await flushPromises();

    expect(editor.open).toBe(true);
    expect(document.activeElement).toBe(objective);
  });

  it('刷新后从工作区草稿恢复参考选择与状态', async () => {
    setManifest(videoAssets);
    const serverContent = content({ objective: '服务端目标', reference_asset_id: '' });
    writeWorkspaceDraft({
      scope: 'S1', document: 'creation-brief', baseRevision: 1,
      baseline: JSON.stringify(serverContent),
      content: content({ objective: '草稿目标', workflow: 'replicate', reference_asset_id: 'V2' }),
      pendingRequest: null,
    });
    const target = createReferenceTarget();
    const wrapper = await renderLoaded(
      flow(),
      brief({ content: serverContent }),
      { referenceTarget: target },
    );

    expect(referenceSelect(target).value).toBe('V2');
    expect((wrapper.get('[data-testid="brief-reference"]').element as HTMLSelectElement).value).toBe('V2');
    expect((wrapper.get('[data-testid="brief-workflow-replicate"]').element as HTMLInputElement).checked).toBe(true);
    expect(target.querySelector('[data-testid="creation-reference-status"]')?.textContent)
      .toContain('翻页特写.mov');
    expect(target.querySelector('[data-testid="creation-reference-status"]')?.textContent)
      .toContain('草稿待保存');
  });

  it('切换会话不串参考选择，切回恢复本会话草稿', async () => {
    const target = createReferenceTarget();
    setManifest(videoAssets);
    const s1Content = content({ objective: 'S1 已保存目标', reference_asset_id: '' });
    const wrapper = await renderLoaded(flow(), brief({ content: s1Content }), { referenceTarget: target });
    await chooseReference(target, 'V1');
    expect(referenceSelect(target).value).toBe('V1');

    api.getCreation.mockResolvedValue({
      brief: brief({ session_id: 'S2', content: content({
        objective: 'S2 目标', workflow: 'replicate', reference_asset_id: 'V2',
      }) }),
      flow: flow({ session_id: 'S2', workflow: 'replicate' }),
    });
    useAgentSessionStore().sessionId = 'S2';
    await nextTick();
    await flushPromises();
    expect(referenceSelect(target).value).toBe('V2');
    expect((wrapper.get('[data-testid="brief-reference"]').element as HTMLSelectElement).value).toBe('V2');

    api.getCreation.mockResolvedValue({
      brief: brief({ content: s1Content }),
      flow: flow(),
    });
    useAgentSessionStore().sessionId = 'S1';
    await nextTick();
    await flushPromises();
    expect(referenceSelect(target).value).toBe('V1');
    expect((wrapper.get('[data-testid="brief-reference"]').element as HTMLSelectElement).value).toBe('V1');
  });

  it('空服务端档案可选参考片并从基线 0 保存', async () => {
    const target = createReferenceTarget();
    setManifest(videoAssets);
    const initial = content({ objective: '', reference_asset_id: '' });
    const wrapper = await renderLoaded(flow({ brief_revision: 0 }), brief({ revision: 0, content: initial }),
      { referenceTarget: target });

    await chooseReference(target, 'V1');
    await wrapper.get('[data-testid="brief-objective"]').setValue('从空档案开始复刻图书讲解。');
    await wrapper.get('[data-testid="creation-brief-form"]').trigger('submit');
    await flushPromises();

    expect(api.saveBrief).toHaveBeenCalledWith('S1', expect.objectContaining({
      base_revision: 0,
      content: expect.objectContaining({ workflow: 'replicate', reference_asset_id: 'V1' }),
    }));
    expect(target.querySelector('[data-testid="creation-reference-status"]')?.textContent)
      .toContain('档案 v1');
  });

  it('服务端档案改变时通知首页引用已变脏', async () => {
    const target = createReferenceTarget();
    setManifest(videoAssets);
    const wrapper = await renderLoaded(flow(), brief(), { referenceTarget: target });

    expect(wrapper.emitted('reference-dirty')?.at(-1)).toEqual([false]);
    await chooseReference(target, 'V1');
    await nextTick();
    expect(wrapper.emitted('reference-dirty')?.at(-1)).toEqual([true]);
  });

  it('运行时禁止更换参考视频', async () => {
    const target = createReferenceTarget();
    setManifest(videoAssets);
    const snapshot = sessionSnapshot();
    snapshot.session.state = 'running';
    useAgentSessionStore().snapshot = snapshot;
    const wrapper = await renderLoaded(flow(), brief(), { referenceTarget: target });

    expect(referenceSelect(target).disabled).toBe(true);
    expect(wrapper.get('[data-testid="brief-reference"]').attributes('disabled')).toBeDefined();
    expect(target.querySelector('[data-testid="creation-reference-slot"]')?.textContent)
      .toContain('当前创作处理中或有待确认项');
  });

  it('待确认时禁止更换参考视频', async () => {
    const target = createReferenceTarget();
    setManifest(videoAssets);
    useAgentSessionStore().snapshot = sessionSnapshot({
      pending_confirmations: [{ confirmation_id: 'C-busy' }],
    });
    const wrapper = await renderLoaded(flow(), brief(), { referenceTarget: target });

    expect(referenceSelect(target).disabled).toBe(true);
    expect(wrapper.get('[data-testid="brief-reference"]').attributes('disabled')).toBeDefined();
    expect(target.querySelector('[data-testid="creation-reference-slot"]')?.textContent)
      .toContain('当前创作处理中或有待确认项');
  });

  it('读取档案期间禁止更换参考视频', async () => {
    const target = createReferenceTarget();
    setManifest(videoAssets);
    api.getCreation.mockReturnValue(new Promise(() => {}));
    renderPanel({ active: true, referenceTarget: target });
    await nextTick();

    expect(referenceSelect(target).disabled).toBe(true);
    expect(target.querySelector('[data-testid="creation-reference-slot"]')?.textContent)
      .toContain('正在读取当前项目档案');
  });

  it('409 保存失败后重试沿用同一请求号', async () => {
    api.saveBrief
      .mockRejectedValueOnce(new ApiError('档案版本冲突', 409, 'E_CONFLICT'))
      .mockResolvedValueOnce(brief({ revision: 2 }));
    const wrapper = await renderLoaded();

    await wrapper.get('[data-testid="creation-brief-form"]').trigger('submit');
    await flushPromises();
    expect(wrapper.get('[data-testid="brief-conflict"]').text()).toContain('版本冲突');

    await wrapper.get('[data-testid="creation-brief-form"]').trigger('submit');
    await flushPromises();
    expect(api.saveBrief).toHaveBeenCalledTimes(2);
    expect(api.saveBrief.mock.calls[0][1].client_request_id)
      .toBe(api.saveBrief.mock.calls[1][1].client_request_id);
  });

  it('空会话读取素材发事件且不创建会话', async () => {
    useAgentSessionStore().sessionId = '';
    setManifest(videoAssets);
    const target = createReferenceTarget();
    const wrapper = renderPanel({ active: true, referenceTarget: target });
    await flushPromises();

    expect(api.getCreation).not.toHaveBeenCalled();
    expect(useAgentSessionStore().sessionId).toBe('');
    expect(wrapper.find('[data-testid="creation-brief-form"]').exists()).toBe(false);
    expect(target.querySelector('[data-testid="creation-reference-edit-brief"]')).toBeNull();
    const readMaterials = target.querySelector<HTMLButtonElement>('[data-testid="creation-reference-read-materials"]');
    expect(readMaterials?.textContent).toContain('读取素材');

    readMaterials?.click();
    await nextTick();
    expect(wrapper.emitted('open-materials')).toEqual([[]]);
    expect(referenceSelect(target).disabled).toBe(true);
  });
});

describe('创作流程', () => {
  it('展示真实步骤状态、任务与产物，render 完成显示成片待核对', async () => {
    const wrapper = await renderLoaded(flow({
      state: 'waiting_confirmation',
      steps: [
        { id: 'requirements', label: '创作需求', state: 'complete', detail: '' },
        { id: 'materials', label: '素材', state: 'complete', detail: '3 个素材', task_id: 'T-inspect' },
        { id: 'render', label: '制作', state: 'complete', detail: '',
          task_id: 'T-render', artifacts: [{ name: '成片.mp4', path: '/out/成片.mp4', exists: false }] },
      ],
      next_action: { kind: 'confirm', label: '核对确认项', enabled: true },
      pending_confirmation_ids: ['C1'],
    }));

    expect(wrapper.get('[data-testid="flow-state"]').text()).toBe('等待确认');
    expect(wrapper.get('[data-testid="flow-step-materials"]').attributes('data-step-state')).toBe('complete');
    expect(wrapper.get('[data-testid="flow-task-materials"]').text()).toContain('T-inspect');
    expect(wrapper.get('[data-testid="flow-step-state-render"]').text()).toBe('成片待核对');
    expect(wrapper.get('[data-testid="flow-step-render"]').text()).toContain('成片.mp4');
    expect(wrapper.get('[data-testid="flow-step-render"]').text()).toContain('缺失');
    expect(wrapper.get('[data-testid="project-pending-count"]').text()).toContain('1 项');
  });

  it('UI-only 动作只定位，不调用继续接口', async () => {
    const wrapper = await renderLoaded(flow({
      next_action: { kind: 'review_plan', label: '查看方案', enabled: true },
    }));
    await wrapper.get('[data-testid="flow-next-action"]').trigger('click');
    expect(wrapper.emitted('focus-plan')).toEqual([[]]);
    expect(api.continueCreation).not.toHaveBeenCalled();

    wrapper.unmount();
    wrappers.splice(wrappers.indexOf(wrapper), 1);
    const confirmWrapper = await renderLoaded(flow({
      state: 'waiting_confirmation',
      next_action: { kind: 'confirm', label: '核对确认项', enabled: true },
      pending_confirmation_ids: ['C1'],
    }));
    await confirmWrapper.get('[data-testid="flow-next-action"]').trigger('click');
    expect(confirmWrapper.emitted('focus-confirmations')).toEqual([[]]);
    expect(api.continueCreation).not.toHaveBeenCalled();

    confirmWrapper.unmount();
    wrappers.splice(wrappers.indexOf(confirmWrapper), 1);
    const referenceWrapper = await renderLoaded(flow({
      workflow: 'replicate',
      next_action: { kind: 'open_reference', label: '打开参考片', enabled: true },
    }));
    await referenceWrapper.get('[data-testid="flow-next-action"]').trigger('click');
    expect(referenceWrapper.emitted('open-reference')).toEqual([[]]);
    expect(api.continueCreation).not.toHaveBeenCalled();

    referenceWrapper.unmount();
    wrappers.splice(wrappers.indexOf(referenceWrapper), 1);
    const outputWrapper = await renderLoaded(flow({
      state: 'complete',
      steps: [{ id: 'render', label: '制作', state: 'complete', detail: '', task_id: 'T-output' }],
      next_action: { kind: 'review_outputs', label: '核对成片', enabled: true },
    }));
    await outputWrapper.get('[data-testid="flow-next-action"]').trigger('click');
    expect(outputWrapper.emitted('focus-task')).toEqual([['T-output']]);
    expect(api.continueCreation).not.toHaveBeenCalled();
  });

  it('服务动作调用继续接口后刷新快照，失败不自动批准', async () => {
    const store = useAgentSessionStore();
    const wrapper = await renderLoaded(flow({
      next_action: { kind: 'inspect_materials', label: '检查素材', enabled: true },
    }));
    await wrapper.get('[data-testid="flow-next-action"]').trigger('click');
    await flushPromises();
    expect(api.continueCreation).toHaveBeenCalledWith('S1', {
      source_version: 'a'.repeat(64), client_request_id: expect.any(String),
    });
    expect(store.refresh).toHaveBeenCalledTimes(1);
    expect(store.backfill).toHaveBeenCalledTimes(1);

    api.continueCreation.mockRejectedValueOnce(new ApiError('上游任务失败', 502, 'E_UPSTREAM'));
    await wrapper.get('[data-testid="flow-next-action"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="flow-error"]').text()).toContain('上游任务失败');
    expect(store.refresh).toHaveBeenCalledTimes(1);
    expect(wrapper.find('[data-testid="confirm-execution"]').exists()).toBe(false);
    await wrapper.get('[data-testid="flow-next-action"]').trigger('click');
    await flushPromises();
    expect(api.continueCreation).toHaveBeenCalledTimes(3);
    expect(api.continueCreation.mock.calls[2][1].client_request_id)
      .toBe(api.continueCreation.mock.calls[1][1].client_request_id);
  });

  it('source_version 过期提示刷新，不沿用旧版本继续', async () => {
    api.continueCreation.mockRejectedValue(new ApiError('source_version 已过期', 409, 'E_SOURCE_VERSION'));
    const wrapper = await renderLoaded(flow({
      next_action: { kind: 'propose_plan', label: '生成方案', enabled: true },
    }));
    await wrapper.get('[data-testid="flow-next-action"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="flow-error"]').text()).toContain('请刷新后再继续');
    expect(wrapper.find('[data-testid="refresh-flow"]').exists()).toBe(true);
  });

  it('工具 envelope 失败保留失败流程并显示嵌套错误', async () => {
    const store = useAgentSessionStore();
    api.continueCreation.mockRejectedValue(new CreationContinueError(
      '模型未配置', flow({ state: 'blocked', next_action: { kind: 'none', label: '暂无下一步', enabled: false } })
    ));
    const wrapper = await renderLoaded(flow({
      next_action: { kind: 'propose_plan', label: '生成方案', enabled: true },
    }));
    await wrapper.get('[data-testid="flow-next-action"]').trigger('click');
    await flushPromises();

    expect(wrapper.get('[data-testid="flow-error"]').text()).toContain('模型未配置');
    expect(wrapper.get('[data-testid="flow-error"]').text()).not.toContain('已推进到');
    expect(wrapper.get('[data-testid="flow-state"]').text()).toBe('需处理');
    expect(store.refresh).not.toHaveBeenCalled();
  });

  it('recover 走 continue 服务动作，无证据时保持 blocked', async () => {
    const store = useAgentSessionStore();
    const blocked = flow({
      state: 'blocked',
      next_action: { kind: 'recover', label: '核查上次续做结果', enabled: true },
    });
    api.continueCreation.mockRejectedValue(new CreationContinueError('尚未找到幂等账本证据', blocked));
    const wrapper = await renderLoaded(blocked);
    expect(wrapper.get('[data-testid="flow-next-action"]').text()).toContain('核查上次续做结果');

    await wrapper.get('[data-testid="flow-next-action"]').trigger('click');
    await flushPromises();
    expect(api.continueCreation).toHaveBeenCalledTimes(1);
    expect(wrapper.emitted('focus-plan')).toBeUndefined();
    expect(wrapper.emitted('focus-confirmations')).toBeUndefined();
    expect(wrapper.get('[data-testid="flow-error"]').text()).toContain('尚未找到幂等账本证据');
    expect(wrapper.get('[data-testid="flow-state"]').text()).toBe('需处理');
    expect(store.refresh).not.toHaveBeenCalled();
  });

  it('旧接口缺字段时使用安全默认值', async () => {
    const wrapper = await renderLoaded({}, { session_id: 'S1', revision: 0 });
    expect((wrapper.get('[data-testid="brief-objective"]').element as HTMLTextAreaElement).value).toBe('');
    expect(wrapper.get('[data-testid="flow-state"]').text()).toBe('需处理');
    expect(wrapper.get('[data-testid="flow-next-action"]').text()).toContain('暂无下一步');
    expect(wrapper.get('[data-testid="flow-next-action"]').attributes('disabled')).toBeDefined();
    expect(wrapper.get('[data-testid="creation-brief-summary"]').text()).toBe('待保存');
  });
});

describe('接口 envelope 兼容', () => {
  it('解析 ok=false 的 result.error.message 与 result.result.message，并带出失败 flow', async () => {
    const actual = await vi.importActual<typeof import('../services/creation-project-api')>(
      '../services/creation-project-api'
    );
    const request = vi.spyOn(apiClient, 'requestLegacy');
    request.mockResolvedValueOnce({
      ok: false,
      result: {
        flow: flow({ state: 'blocked' }),
        error: { message: '模型未配置' },
      },
    });
    await expect(actual.creationProjectApi.continueCreation('S1', {
      source_version: 'a'.repeat(64), client_request_id: 'r1',
    })).rejects.toMatchObject({ message: '模型未配置', flow: { state: 'blocked' } });

    request.mockResolvedValueOnce({
      ok: false,
      result: {
        flow: flow({ state: 'blocked' }),
        result: { message: '素材目录不可用' },
      },
    });
    await expect(actual.creationProjectApi.continueCreation('S1', {
      source_version: 'a'.repeat(64), client_request_id: 'r2',
    })).rejects.toMatchObject({ message: '素材目录不可用', flow: { state: 'blocked' } });

    request.mockResolvedValueOnce({
      ok: true,
      result: { action: 'inspect_materials', flow: flow() },
    });
    const success = await actual.creationProjectApi.continueCreation('S1', {
      source_version: 'a'.repeat(64), client_request_id: 'r3',
    });
    expect(success.action).toBe('inspect_materials');
    expect(success.flow.next_action.kind).toBe('inspect_materials');

    request.mockResolvedValueOnce({
      ok: true,
      result: {
        action: 'recover',
        flow: flow({
          state: 'blocked',
          next_action: { kind: 'recover', label: '核查上次续做结果', enabled: true },
        }),
        result: { ok: false, message: '尚未找到上次续做的幂等结果证据' },
      },
    });
    await expect(actual.creationProjectApi.continueCreation('S1', {
      source_version: 'b'.repeat(64), client_request_id: 'r4',
    })).rejects.toMatchObject({
      message: '尚未找到上次续做的幂等结果证据',
      flow: { state: 'blocked', next_action: { kind: 'recover' } },
    });
  });
});

describe('轮询', () => {
  it('active=false 不加载不轮询，激活后才读取', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'Date'] });
    const wrapper = renderPanel({ active: false });
    await flushPromises();
    await vi.advanceTimersByTimeAsync(5000);
    expect(api.getCreation).not.toHaveBeenCalled();

    await wrapper.setProps({ active: true });
    await flushPromises();
    expect(api.getCreation).toHaveBeenCalledTimes(1);
  });

  it('执行中每 2 秒刷新，停工后不请求，卸载停止', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'Date'] });
    api.getCreation.mockResolvedValue({ brief: brief(), flow: flow({ state: 'running' }) });
    const wrapper = renderPanel();
    await flushPromises();
    expect(api.getCreation).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(2100);
    await flushPromises();
    expect(api.getCreation).toHaveBeenCalledTimes(2);

    api.getCreation.mockResolvedValue({ brief: brief(), flow: flow({ state: 'complete' }) });
    await vi.advanceTimersByTimeAsync(2100);
    await flushPromises();
    expect(api.getCreation).toHaveBeenCalledTimes(3);

    await vi.advanceTimersByTimeAsync(6000);
    await flushPromises();
    expect(api.getCreation).toHaveBeenCalledTimes(3);

    api.getCreation.mockResolvedValue({ brief: brief(), flow: flow({ state: 'running' }) });
    useAgentSessionStore().snapshot = sessionSnapshot({ events_seq: 1 });
    await nextTick();
    await flushPromises();
    expect(api.getCreation).toHaveBeenCalledTimes(4);

    wrapper.unmount();
    wrappers.splice(wrappers.indexOf(wrapper), 1);
    await vi.advanceTimersByTimeAsync(10_000);
    expect(api.getCreation).toHaveBeenCalledTimes(4);
  });
});

describe('参考片映射桥接', () => {
  async function renderReferenceWorkspace(briefContent: CreationBriefContent, plan: unknown = null) {
    api.getCreation.mockResolvedValue({
      brief: brief({ revision: 4, content: briefContent }),
      flow: null,
    });
    const agent = useAgentSessionStore();
    agent.snapshot = sessionSnapshot({ plan });
    const replicate = useReplicateStore();
    replicate.referenceAssetId = 'REF';
    replicate.shots = [{
      shot_id: 'shot_001',
      reference_start_seconds: 0,
      reference_end_seconds: 3,
      source_asset_id: 'SRC',
      source_start_seconds: 0,
      source_end_seconds: 3,
    }];
    const analysis = useAnalysisStore();
    analysis.currentMeta = {
      analysis_id: 'A1', reference_asset_id: 'REF', state: 'succeeded',
    } as any;
    vi.spyOn(replicate, 'restoreDraftAssets').mockResolvedValue();
    vi.spyOn(replicate, 'loadDefaultOutputDir').mockResolvedValue();
    const wrapper = shallowMount(AgentReferenceWorkspace, {
      global: {
        stubs: {
          ReferenceAnalysisPanel: true,
          ShotMappingEditor: true,
          VideoGeneration: true,
          TaskResult: true,
        },
      },
    });
    wrappers.push(wrapper);
    await flushPromises();
    return { wrapper, replicate, agent };
  }

  it('只在项目档案 workflow=replicate 时显示桥接按钮', async () => {
    const mix = await renderReferenceWorkspace(content({ workflow: 'mix', reference_asset_id: '' }));
    expect(mix.wrapper.find('[data-testid="reference-plan-bridge"]').exists()).toBe(false);

    mix.wrapper.unmount();
    wrappers.splice(wrappers.indexOf(mix.wrapper), 1);
    const replicate = await renderReferenceWorkspace(content({ workflow: 'replicate', reference_asset_id: 'REF' }));
    expect(replicate.wrapper.get('[data-testid="reference-plan-bridge"]').text()).toContain('采用镜头映射到项目方案');
  });

  it('已有方案必须勾选新版本后提交，成功后刷新并显示进入流程预览', async () => {
    const plan = {
      plan_id: 'P1', session_id: 'S1', revision: 2, mode: 'shots',
      options: {}, shots: [], unsupported: [],
    };
    const { wrapper, agent } = await renderReferenceWorkspace(
      content({ workflow: 'replicate', reference_asset_id: 'REF' }),
      plan,
    );
    const button = wrapper.get('[data-testid="reference-plan-adopt"]');
    expect(button.attributes('disabled')).toBeDefined();
    await wrapper.get('[data-testid="reference-plan-replace-existing"]').setValue(true);
    await nextTick();
    expect(button.attributes('disabled')).toBeUndefined();

    await button.trigger('click');
    await flushPromises();
    expect(api.createReferencePlan).toHaveBeenCalledTimes(1);
    expect(api.createReferencePlan.mock.calls[0][1]).toMatchObject({
      analysis_id: 'A1',
      reference_asset_id: 'REF',
      base_plan_revision: 2,
      brief_revision: 4,
      replace_existing_plan: true,
    });
    expect(api.createReferencePlan.mock.calls[0][1].shots).toEqual([{
      shot_id: 'shot_001',
      reference_start_seconds: 0,
      reference_end_seconds: 3,
      source_asset_id: 'SRC',
      source_start_seconds: 0,
      source_end_seconds: 3,
    }]);
    expect(api.createReferencePlan.mock.calls[0][1].options).toEqual({
      golden_three_seconds: false,
      shuffle_shots: false,
      micro_zoom: false,
      width: 1080,
      height: 1920,
      fps: 30,
      target_duration_seconds: 15,
      output_count: 1,
    });
    expect(wrapper.get('[data-testid="reference-plan-status"]').text()).toContain('已进入流程预览');
    expect(agent.refresh).toHaveBeenCalledTimes(1);
    expect(agent.backfill).toHaveBeenCalledTimes(1);
  });

  it('CAS 失败保留映射，重试沿用同一请求号', async () => {
    api.createReferencePlan.mockRejectedValue(new ApiError('方案版本冲突', 409, 'E_PLAN_CONFLICT'));
    const { wrapper, replicate } = await renderReferenceWorkspace(
      content({ workflow: 'replicate', reference_asset_id: 'REF' }),
    );
    const original = JSON.stringify(replicate.shots);
    await wrapper.get('[data-testid="reference-plan-adopt"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="reference-plan-error"]').text()).toContain('当前方案版本已更新');
    expect(JSON.stringify(replicate.shots)).toBe(original);

    await wrapper.get('[data-testid="reference-plan-adopt"]').trigger('click');
    await flushPromises();
    expect(api.createReferencePlan).toHaveBeenCalledTimes(2);
    expect(api.createReferencePlan.mock.calls[0][1].client_request_id)
      .toBe(api.createReferencePlan.mock.calls[1][1].client_request_id);
    expect(JSON.stringify(replicate.shots)).toBe(original);
  });
});
