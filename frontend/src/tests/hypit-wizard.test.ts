// @vitest-environment happy-dom
/**
 * P5-1：爆款复刻页默认进入 Hypit 向导，六步走完能提交 `hypit_replicate`。
 *
 * 断言的都是「用户能看见/能点到」的东西：默认落在哪个选项卡、tab 文案、步骤条、
 * 提交载荷的字段、进度 stage 的中文映射、失败时的中文兜底。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import ReplicateView from '../views/ReplicateView.vue';
import { apiClient } from '../services/api-client';
import { useAssetStore } from '../stores/asset-store';
import { useReplicateStore } from '../stores/replicate-store';
import { useTaskStore } from '../stores/task-store';
import { HYPIT_WIZARD_STEPS } from '../components/replicate/hypit/constants';
import type { HypitReplicateTaskPayload, VideoAsset } from '../types/api';

function asset(id: string, name: string, extra: Partial<VideoAsset> = {}): VideoAsset {
  return {
    id,
    asset_id: id,
    path: `D:\\素材\\${name}`,
    name,
    duration: 12,
    duration_seconds: 12,
    width: 1080,
    height: 1920,
    fps: 30,
    size_bytes: 1024,
    ...extra,
  };
}

/** Hypit 完整可用（health 自检三类检查全过） */
function mockHypitHealthy() {
  vi.spyOn(apiClient, 'getHypitHealth').mockResolvedValue({
    ok: true,
    enabled: true,
    reason: '',
    browser: { ok: true },
  } as never);
}

async function mountView() {
  const wrapper = mount(ReplicateView, {
    global: { stubs: { ReferencePlayer: true, ShotMappingEditor: true } },
  });
  await flushPromises();
  return wrapper;
}

/** 点「下一步」并等渲染 */
async function next(wrapper: ReturnType<typeof mount>) {
  await wrapper.get('[data-testid="hypit-next"]').trigger('click');
  await flushPromises();
}

/**
 * 把当前模板所有必填项填上。
 *
 * 三套模板的必填键不同（koubo: TITLE/SUBTITLE，ranking: TITLE/ROW1-3，
 * street: QUESTION/ANSWER），靠 `is-missing` 类识别还缺哪个，比在这里抄一份清单稳。
 */
async function fillRequired(wrapper: ReturnType<typeof mount>) {
  for (const input of wrapper.findAll('.input-field.is-missing')) {
    await input.setValue('测试文案');
  }
}

describe('P5-1 爆款复刻默认进入 Hypit 向导', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.spyOn(globalThis, 'fetch').mockRejectedValue(new Error('offline in test'));
    vi.spyOn(apiClient, 'getSettings').mockResolvedValue({ output_dir: 'D:\\输出' } as never);
    mockHypitHealthy();
  });
  afterEach(() => vi.restoreAllMocks());

  it('默认就是 Hypit 向导，不是快速模式；没有不可用黄条', async () => {
    const wrapper = await mountView();

    expect(wrapper.find('[data-testid="hypit-wizard"]').exists()).toBe(true);
    expect(wrapper.find('[data-testid="replicate-quick-mode"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="hypit-fallback-banner"]').exists()).toBe(false);

    // 第一步就是「导入参考片」
    expect(wrapper.find('[data-testid="hypit-step-reference"]').exists()).toBe(true);

    // 六个步骤全在步骤条里
    for (const s of HYPIT_WIZARD_STEPS) {
      expect(wrapper.find(`[data-testid="hypit-stepper-${s.id}"]`).exists()).toBe(true);
    }
    expect(wrapper.findAll('.stepper-item')).toHaveLength(6);
    expect(wrapper.get('.stepper-item.active').text()).toContain('导入参考片');

    wrapper.unmount();
  });

  it('两个选项卡的文案：Hypit 推荐 + 快速模式（不用 Hypit），默认高亮第一个', async () => {
    const wrapper = await mountView();

    const hypitTab = wrapper.get('[data-testid="replicate-tab-hypit"]');
    const quickTab = wrapper.get('[data-testid="replicate-tab-quick"]');
    expect(hypitTab.text()).toContain('Hypit 智能复刻');
    expect(hypitTab.text()).toContain('推荐');
    expect(quickTab.text()).toContain('快速模式');
    expect(quickTab.text()).toContain('不用 Hypit');
    expect(hypitTab.classes()).toContain('active');
    expect(quickTab.classes()).not.toContain('active');

    wrapper.unmount();
  });

  it('点「快速模式」tab 才切走，切走后向导消失、逐镜复刻布局出现', async () => {
    const wrapper = await mountView();

    await wrapper.get('[data-testid="replicate-tab-quick"]').trigger('click');
    await flushPromises();

    expect(wrapper.find('[data-testid="hypit-wizard"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="replicate-quick-mode"]').exists()).toBe(true);
    expect(wrapper.get('[data-testid="replicate-tab-quick"]').classes()).toContain('active');

    // 还能切回来
    await wrapper.get('[data-testid="replicate-tab-hypit"]').trigger('click');
    await flushPromises();
    expect(wrapper.find('[data-testid="hypit-wizard"]').exists()).toBe(true);

    wrapper.unmount();
  });

  it('六步走完提交 hypit_replicate：载荷字段与契约 §2.1 一致', async () => {
    const assetStore = useAssetStore();
    assetStore.assets = [asset('a1', '我的口播.mp4'), asset('a2', '素材二.mp4'), asset('ref1', '爆款参考.mp4')];
    const replicateStore = useReplicateStore();
    replicateStore.outputDir = 'D:\\输出';

    const createSpy = vi.spyOn(apiClient, 'createTask').mockResolvedValue({
      task_id: 'task_hypit_1',
      client_request_id: 'hypit_1',
      state: 'queued',
      created_at: new Date().toISOString(),
    } as never);
    const trackSpy = vi.spyOn(useTaskStore(), 'trackTask').mockResolvedValue(undefined as never);

    const wrapper = await mountView();

    // 1) 导入参考片
    await wrapper.get('[data-testid="hypit-reference-select"]').setValue('ref1');
    await next(wrapper);
    expect(wrapper.get('.stepper-item.active').text()).toContain('选模板');

    // 2) 选模板：排行榜
    await wrapper.get('[data-testid="hypit-template-ranking"]').trigger('click');
    await next(wrapper);
    expect(wrapper.get('.stepper-item.active').text()).toContain('放素材');

    // 3) 放素材：两个都勾上
    await wrapper.get('[data-testid="hypit-asset-a1"]').trigger('click');
    await wrapper.get('[data-testid="hypit-asset-a2"]').trigger('click');
    await next(wrapper);
    expect(wrapper.get('.stepper-item.active').text()).toContain('填替换内容');

    // 4) 填替换内容（模板字段）：ranking 的 TITLE / ROW1-3 都是必填，漏一个就出不了片
    await wrapper.get('[data-testid="hypit-replace-TITLE"]').setValue('国产剧 Top5');
    await wrapper.get('[data-testid="hypit-replace-ROW1"]').setValue('第 1 名《狂飙》');
    await wrapper.get('[data-testid="hypit-replace-ROW2"]').setValue('第 2 名《漫长的季节》');
    await wrapper.get('[data-testid="hypit-replace-ROW3"]').setValue('第 3 名《山海情》');
    await next(wrapper);
    expect(wrapper.get('.stepper-item.active').text()).toContain('预览');

    // 5) 预览 → 出片
    await next(wrapper);

    expect(createSpy).toHaveBeenCalledTimes(1);
    // createTask 的静态入参是老三类载荷，Hypit 载荷是它的同构变体，这里按精确类型读回
    const payload = createSpy.mock.calls[0][0] as unknown as HypitReplicateTaskPayload;
    expect(payload.type).toBe('hypit_replicate');
    expect(payload.inputs.asset_ids).toEqual(['a1', 'a2']);
    expect(payload.inputs.reference_asset_id).toBe('ref1');
    expect(payload.inputs.hypit.template_id).toBe('ranking');
    expect(payload.inputs.hypit.replace).toEqual({
      TITLE: '国产剧 Top5',
      ROW1: '第 1 名《狂飙》',
      ROW2: '第 2 名《漫长的季节》',
      ROW3: '第 3 名《山海情》',
    });
    expect(payload.inputs.hypit.draft_bundle).toBeNull();
    expect(payload.output_dir).toBe('D:\\输出');
    expect(payload.client_request_id).toMatch(/^hypit_\d+$/);
    // 不再发空的 shot_mapping（旧缺陷）
    expect(payload.inputs).not.toHaveProperty('shot_mapping');

    expect(trackSpy).toHaveBeenCalledWith('task_hypit_1');
    // 提交后进入第 6 步「出片」
    expect(wrapper.find('[data-testid="hypit-step-result"]').exists()).toBe(true);
    expect(wrapper.get('.stepper-item.active').text()).toContain('出片');

    wrapper.unmount();
  });

  it('素材一个都没勾时不让进下一步，并说明原因', async () => {
    const assetStore = useAssetStore();
    assetStore.assets = [asset('a1', '素材一.mp4')];

    const wrapper = await mountView();
    await next(wrapper); // reference → template
    await next(wrapper); // template → assets
    expect(wrapper.find('[data-testid="hypit-step-assets"]').exists()).toBe(true);

    await next(wrapper); // 缺素材，应被拦住
    expect(wrapper.find('[data-testid="hypit-step-assets"]').exists()).toBe(true);
    expect(wrapper.get('[data-testid="hypit-advance-hint"]').text()).toContain('至少挑 1 个素材');

    wrapper.unmount();
  });

  it('预览步贴了自己的画面方案：draft_bundle 传 dict，不传字符串（后端按 dict 校验）', async () => {
    const assetStore = useAssetStore();
    assetStore.assets = [asset('a1', '素材一.mp4')];
    const createSpy = vi.spyOn(apiClient, 'createTask').mockResolvedValue({
      task_id: 'task_hypit_draft',
      client_request_id: 'hypit_draft',
      state: 'queued',
      created_at: new Date().toISOString(),
    } as never);
    const taskStore = useTaskStore();
    vi.spyOn(taskStore, 'trackTask').mockResolvedValue(undefined as never);

    const wrapper = await mountView();
    await next(wrapper); // reference
    await next(wrapper); // template
    await wrapper.get('[data-testid="hypit-asset-a1"]').trigger('click');
    await next(wrapper); // assets → replace
    await fillRequired(wrapper); // 必填项不填就进不了预览
    await next(wrapper); // replace → preview

    const draft = '{"version":1,"tracks":[{"type":"video"}]}';
    await wrapper.get('[data-testid="hypit-draft-json"]').setValue(draft);
    await next(wrapper); // 出片

    expect(createSpy).toHaveBeenCalledTimes(1);
    const payload = createSpy.mock.calls[0][0] as unknown as HypitReplicateTaskPayload;
    expect(payload.inputs.hypit.draft_bundle).toEqual({ version: 1, tracks: [{ type: 'video' }] });
    expect(typeof payload.inputs.hypit.draft_bundle).toBe('object');

    wrapper.unmount();
  });

  it('进度按契约 §2.2 映射中文：stage=hypit-observe 显示「正在渲染出片」', async () => {
    const assetStore = useAssetStore();
    assetStore.assets = [asset('a1', '素材一.mp4')];
    vi.spyOn(apiClient, 'createTask').mockResolvedValue({
      task_id: 'task_hypit_2',
      client_request_id: 'hypit_2',
      state: 'queued',
      created_at: new Date().toISOString(),
    } as never);
    const taskStore = useTaskStore();
    vi.spyOn(taskStore, 'trackTask').mockResolvedValue(undefined as never);

    const wrapper = await mountView();
    await next(wrapper); // reference（不选也行）
    await next(wrapper); // template
    await wrapper.get('[data-testid="hypit-asset-a1"]').trigger('click');
    await next(wrapper); // assets → replace
    await fillRequired(wrapper); // 必填项不填就进不了预览
    await next(wrapper); // replace → preview
    await next(wrapper); // preview → submit

    // 后端事件推进到 hypit-observe
    taskStore.taskMap = {
      task_hypit_2: {
        task_id: 'task_hypit_2',
        client_request_id: 'hypit_2',
        type: 'replicate',
        state: 'running',
        stage: 'hypit-observe',
        progress: 60,
        seq: 3,
        output_dir: '',
        result: null,
        error: null,
        created_at: '',
        updated_at: '',
      },
    };
    await flushPromises();

    expect(wrapper.get('[data-testid="hypit-progress-stage"]').text()).toContain('正在渲染出片');
    expect(wrapper.get('[data-testid="hypit-progress"]').text()).toContain('60%');

    wrapper.unmount();
  });

  it('任务失败时把 E_HYPIT_* 翻成中文，并给「改用快速模式」的出口', async () => {
    const assetStore = useAssetStore();
    assetStore.assets = [asset('a1', '素材一.mp4')];
    vi.spyOn(apiClient, 'createTask').mockResolvedValue({
      task_id: 'task_hypit_3',
      client_request_id: 'hypit_3',
      state: 'queued',
      created_at: new Date().toISOString(),
    } as never);
    const taskStore = useTaskStore();
    vi.spyOn(taskStore, 'trackTask').mockResolvedValue(undefined as never);

    const wrapper = await mountView();
    await next(wrapper);
    await next(wrapper);
    await wrapper.get('[data-testid="hypit-asset-a1"]').trigger('click');
    await next(wrapper); // assets → replace
    await fillRequired(wrapper); // 必填项不填就进不了预览
    await next(wrapper); // replace → preview
    await next(wrapper); // preview → submit

    taskStore.taskMap = {
      task_hypit_3: {
        task_id: 'task_hypit_3',
        client_request_id: 'hypit_3',
        type: 'replicate',
        state: 'failed',
        stage: 'hypit-observe',
        progress: 55,
        seq: 4,
        output_dir: '',
        result: null,
        error: { code: 'E_HYPIT_OBSERVE', message: '渲染失败', detail: 'E_HYPIT_OBSERVE: 原始上游失败原因 poll timeout after 900s' },
        created_at: '',
        updated_at: '',
      },
    };
    await flushPromises();

    expect(wrapper.find('[data-testid="hypit-error-card"]').exists()).toBe(true);
    const title = wrapper.get('[data-testid="hypit-error-title"]').text();
    expect(title).toBe('渲染中途失败或等太久了');
    // 工程细节折叠起来，不甩在标题上
    expect(wrapper.get('[data-testid="hypit-error-card"]').text()).toContain('技术细节');
    expect(wrapper.get('[data-testid="hypit-error-card"]').text()).toContain('原始上游失败原因 poll timeout after 900s');

    await wrapper.get('[data-testid="hypit-error-quick"]').trigger('click');
    await flushPromises();
    expect(wrapper.find('[data-testid="replicate-quick-mode"]').exists()).toBe(true);

    wrapper.unmount();
  });

  it('出片报告与「关于 Hypit」都保留署名与版权（许可证 1(c) 红线）', async () => {
    const assetStore = useAssetStore();
    assetStore.assets = [asset('a1', '素材一.mp4')];
    vi.spyOn(apiClient, 'createTask').mockResolvedValue({
      task_id: 'task_hypit_ok',
      client_request_id: 'hypit_ok',
      state: 'queued',
      created_at: new Date().toISOString(),
    } as never);
    const taskStore = useTaskStore();
    vi.spyOn(taskStore, 'trackTask').mockResolvedValue(undefined as never);

    const wrapper = await mountView();
    await next(wrapper);
    await next(wrapper);
    await wrapper.get('[data-testid="hypit-asset-a1"]').trigger('click');
    await next(wrapper); // assets → replace
    await fillRequired(wrapper); // 必填项不填就进不了预览
    await next(wrapper); // replace → preview
    await next(wrapper); // preview → submit

    // 「关于 Hypit」弹窗（原关于页入口）：名称 + 版权 + 1(c) 说明都在
    await wrapper.get('[data-testid="replicate-more-trigger"]').trigger('click');
    await wrapper.get('[data-testid="open-hypit-about"]').trigger('click');
    await flushPromises();
    const dialog = wrapper.get('[data-testid="hypit-about-dialog"]');
    expect(dialog.text()).toContain('Hypit');
    expect(dialog.text()).toContain('© 2026 Hypit.AI');
    expect(dialog.text()).toContain('1(c)');
    expect(dialog.text()).toContain('出片成品的版权与使用权归你本人');
    await wrapper.get('[data-testid="hypit-about-close"]').trigger('click');

    // 出片报告底部固定署名
    taskStore.taskMap = {
      task_hypit_ok: {
        task_id: 'task_hypit_ok',
        client_request_id: 'hypit_ok',
        type: 'hypit_replicate',
        state: 'succeeded',
        stage: 'publishing',
        progress: 100,
        seq: 9,
        output_dir: 'D:\\输出',
        result: { output_files: ['D:\\输出\\九日AI剪辑_hypit.mp4'], output_media_urls: [] },
        error: null,
        created_at: '',
        updated_at: '',
      },
    };
    await flushPromises();

    const report = wrapper.get('[data-testid="hypit-report"]');
    expect(report.text()).toContain('出片完成');
    expect(report.text()).toContain('九日AI剪辑_hypit.mp4');
    const attribution = report.get('[data-testid="hypit-attribution"]');
    expect(attribution.text()).toContain('© 2026 Hypit.AI');
    expect(attribution.text()).toContain('本片由 Hypit');

    wrapper.unmount();
  });

  it('必填项没填时卡在填替换内容，并点名还差哪几项', async () => {
    // koubo 的 TITLE / SUBTITLE 在后端模板里是 required 且没有 default：
    // 留空一定在门禁那步失败，用户却在填表时看不出问题。必须在这里拦下。
    const assetStore = useAssetStore();
    assetStore.assets = [asset('a1', '素材一.mp4')];

    const wrapper = await mountView();
    await next(wrapper); // reference
    await next(wrapper); // template（默认 koubo）
    await wrapper.get('[data-testid="hypit-asset-a1"]').trigger('click');
    await next(wrapper); // assets → replace

    await next(wrapper); // 想直接进预览
    expect(wrapper.get('.stepper-item.active').text()).toContain('填替换内容');
    expect(wrapper.get('[data-testid="hypit-advance-hint"]').text()).toContain('还差必填项');

    // 只填一半仍然不放行
    await wrapper.get('[data-testid="hypit-replace-TITLE"]').setValue('这期讲什么');
    await next(wrapper);
    expect(wrapper.get('.stepper-item.active').text()).toContain('填替换内容');

    await fillRequired(wrapper);
    await next(wrapper);
    expect(wrapper.get('.stepper-item.active').text()).toContain('预览');

    wrapper.unmount();
  });

  it('替换项超过模板字数上限时不让进预览，并说明哪一项超了', async () => {
    // 请求体允许 200 字，但 koubo 的主标题只允许 40 字；超了门禁校验一定拒。
    const assetStore = useAssetStore();
    assetStore.assets = [asset('a1', '素材一.mp4')];

    const wrapper = await mountView();
    await next(wrapper); // reference
    await next(wrapper); // template（默认 koubo）
    await wrapper.get('[data-testid="hypit-asset-a1"]').trigger('click');
    await next(wrapper); // assets → replace

    await fillRequired(wrapper);
    await wrapper.get('[data-testid="hypit-replace-TITLE"]').setValue('字'.repeat(41));
    await next(wrapper);

    expect(wrapper.get('.stepper-item.active').text()).toContain('填替换内容');
    expect(wrapper.get('[data-testid="hypit-advance-hint"]').text()).toContain('太长');

    wrapper.unmount();
  });
});
