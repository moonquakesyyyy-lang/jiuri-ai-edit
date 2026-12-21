import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createPinia, setActivePinia } from 'pinia';
import { flushPromises, mount } from '@vue/test-utils';
import { apiClient, ApiError } from '../services/api-client';
import { legacyApi } from '../services/legacy-api';
import { useVideoGenerationStore } from '../stores/video-generation-store';
import { useAssetStore } from '../stores/asset-store';
import { useReplicateStore } from '../stores/replicate-store';
import { useAppStore } from '../stores/app-state';
import ToolsView from '../views/ToolsView.vue';
import ShotMappingEditor from '../components/replicate/ShotMappingEditor.vue';
import ReplicateView from '../views/ReplicateView.vue';
import { useAnalysisStore } from '../stores/analysis-store';
import { shotGenerationDraft } from '../utils/shot-generation-draft';
import { REPLICATE_DRAFT_KEY, VIDEO_TARGET_KEY } from '../stores/replicate-draft';

const output = 'D:/output/generated.mp4';
const shot = { shot_id: 'shot_001', reference_start_seconds: 0, reference_end_seconds: 3,
  source_asset_id: '', source_start_seconds: 0, source_end_seconds: 3 };
const paths: string[] = [];
function fixture() {
  let polls = 0;
  return vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const url = new URL(String(input));
    paths.push(`${init?.method || 'GET'} ${url.pathname}`);
    const bodies: Record<string, unknown> = {
      '/api/v1/stock/status': {}, '/api/v1/skills': { skills: [] },
      '/api/v1/video/capability': { ready: true, profile: 'local-fixture', idempotent_submission: true },
      '/api/v1/settings': { output_dir: 'D:/output' },
      '/api/v1/assets/ref_1': { asset_id: 'ref_1', path: 'D:/reference.mp4', duration: 8,
        width: 320, height: 256, fps: 30, media_url: '/signed/reference.mp4' },
      '/api/v1/video/gen': { job_id: 'job_video_1' },
      '/api/v1/assets/import': { assets: [{ asset_id: 'generated_1', path: output,
        duration: 6, width: 320, height: 256, fps: 15,
        media_url: '/signed/generated.mp4', name: 'generated.mp4' }], errors: [] },
    };
    let body = bodies[url.pathname];
    if (url.pathname === '/api/v1/legacy/jobs/job_video_1') {
      polls++;
      body = { id: 'job_video_1', status: polls === 1 ? 'queued' : 'done',
        progress: polls === 1 ? 0 : 100, outputs: polls === 1 ? [] : [output] };
    }
    if (body === undefined) throw new Error(`Unexpected request: ${url.pathname}`);
    return new Response(JSON.stringify(body), { status: 200 });
  });
}

beforeEach(() => {
  localStorage.clear();
  setActivePinia(createPinia());
  vi.useFakeTimers();
  apiClient.setMockEnabled(false);
  window.__JIURI_BOOTSTRAP__ = { apiBaseUrl: 'http://127.0.0.1:8760', sessionToken: 'test-token',
    desktop: false, frontendMode: 'dist', appVersion: 'test' };
  paths.length = 0;
});
afterEach(() => { vi.restoreAllMocks(); vi.useRealTimers(); });

describe('分镜生成素材用户流程', () => {
  it('对话内复用生成表单，费用确认后提交并回填原镜', async () => {
    fixture();
    const replicate = useReplicateStore();
    replicate.referenceAssetId = 'ref_1'; replicate.shots = [{ ...shot }];
    const video = useVideoGenerationStore();
    video.prepareShot(replicate.shots[0], 'agent-chat');
    video.prompt = '书本缓慢翻页';
    expect(useAppStore().currentView).toBe('agent-chat');
    const wrapper = mount(ToolsView, { props: { videoOnly: true } });
    await flushPromises();
    expect(paths.some(path => path.includes('/stock/') || path.includes('/skills'))).toBe(false);
    expect(wrapper.find('[role="tablist"]').exists()).toBe(false);
    expect(wrapper.get('[data-testid="video-submit"]').attributes('disabled')).toBeDefined();
    await wrapper.get('[data-testid="video-fee-confirm"]').setValue(true);
    await wrapper.get('[data-testid="video-submit"]').trigger('click');
    await flushPromises();
    expect(video.jobId).toBe('job_video_1');
    await video.refresh();
    await flushPromises();
    await wrapper.get('[data-testid="video-apply-shot"]').trigger('click');
    await flushPromises();
    expect(replicate.shots[0].source_asset_id).toBe('generated_1');
    expect(useAppStore().currentView).toBe('agent-chat');
    expect(video.target).toBeNull();
    wrapper.unmount();
  });
  it('刷新后准备下一镜先查询上次任务终态', async () => {
    fixture();
    const replicate = useReplicateStore();
    replicate.referenceAssetId = 'ref_1'; replicate.shots = [{...shot}];
    const video = useVideoGenerationStore();
    video.prepareShot(replicate.shots[0], 'agent-chat');
    video.prompt = '书本翻页'; video.feeConfirmed = true;
    await video.submit();
    await video.refresh();
    await video.importOutput(output, true);
    expect(useAppStore().currentView).toBe('agent-chat');
    setActivePinia(createPinia());
    const restored = useVideoGenerationStore();
    expect(restored.job).toBeNull();
    expect(restored.active).toBe(true);
    const wrapper = mount(ToolsView, {props: {videoOnly: true}});
    await flushPromises();
    expect(restored.active).toBe(false);
    restored.prepareShot(useReplicateStore().shots[0], 'agent-chat');
    expect(restored.target?.returnView).toBe('agent-chat');
    expect(restored.feeConfirmed).toBe(false);
    wrapper.unmount();
  });
  it('保留参考片同一镜头的多次结果并允许切回旧结果', async () => {
    fixture();
    vi.spyOn(legacyApi, 'videoGen').mockResolvedValueOnce({ job_id: 'job_old' } as any)
      .mockResolvedValueOnce({ job_id: 'job_new' } as any);
    vi.spyOn(legacyApi, 'getJob').mockImplementation(async id => ({ id, state: 'done', status: 'done',
      outputs: [id === 'job_old' ? output : 'D:/output/new.mp4'] }) as any);
    const replicate = useReplicateStore();
    replicate.referenceAssetId = 'ref_1'; replicate.shots = [{ ...shot }];
    const video = useVideoGenerationStore();
    video.prepareShot(replicate.shots[0]);
    const oldPrompt = '旧版本提示词';
    video.prompt = oldPrompt;
    video.feeConfirmed = true;
    await video.submit();
    video.prepareShot(replicate.shots[0]);
    video.prompt = '新版本提示词';
    video.feeConfirmed = true;
    await video.submit();
    expect(video.historyForTarget.map(item => item.jobId)).toEqual(['job_new', 'job_old']);
    expect(await video.selectHistory('job_old')).toBe(true);
    expect(video.outputs).toEqual([output]);
    expect(video.prompt).toBe('旧版本提示词');
    expect(video.historyForTarget).toHaveLength(2);
    const view = mount(ToolsView, { props: { videoOnly: true } });
    await flushPromises();
    expect(view.get('[data-testid="video-history-select"]').findAll('option')).toHaveLength(2);
    await view.get('[data-testid="video-history-select"]').setValue('job_new');
    await flushPromises();
    expect(video.outputs).toEqual(['D:/output/new.mp4']);
    expect(video.feeConfirmed).toBe(false);
    view.unmount();
    setActivePinia(createPinia());
    const restored = useVideoGenerationStore();
    expect(restored.history).toHaveLength(2);
    await restored.refresh();
    expect(await restored.selectHistory('job_old')).toBe(true);
    expect(restored.prompt).toBe(oldPrompt);
    video.prepareShot({ ...shot, shot_id: 'shot_002' });
    expect(video.historyForTarget).toHaveLength(0);
    expect(video.history.find(item => item.jobId === 'job_old')?.prompt).toBe(oldPrompt);
  });
  it('已确认的分析带入可编辑草案，参考帧用于图生视频', async () => {
    fixture();
    const replicate = useReplicateStore();
    replicate.referenceAssetId = 'ref_1'; replicate.shots = [{ ...shot }];
    const result = { reference_asset_id: 'ref_1', state: 'partial' as const,
      confirmation: { confirmed_shot_ids: [shot.shot_id] },
      shots: [{ shot_id: shot.shot_id, start: 0, end: 3, needs_confirmation: true,
        material: { items: [{ description: '桌面上的书本缓慢翻页' }] },
        visual: { camera: { motion: '缓慢推进' } } }] };
    useAnalysisStore().currentResult = result;
    const video = useVideoGenerationStore();
    video.prepareShot(replicate.shots[0]);
    expect(video.prompt).toContain('桌面上的书本缓慢翻页');
    expect(video.prompt).toContain('缓慢推进');
    expect(shotGenerationDraft(shot, 'another_ref', result).prompt).toBe('');
    expect(shotGenerationDraft(shot, 'ref_1', { ...result, confirmation: {} }).prompt).toBe('');
    const extract = vi.spyOn(apiClient, 'requestLegacy').mockResolvedValueOnce({ path: 'D:/frame.jpg',
      preview_url: '/api/v1/assets/ref_1/frames/abcdef?exp=1&sig=test' });
    await video.useReferenceFrame();
    expect(extract.mock.calls[0][0]).toBe('/assets/ref_1/frame');
    expect(video.kind).toBe('i2v'); expect(video.image).toBe('D:/frame.jpg');
    expect(video.feeConfirmed).toBe(false);
    const view = mount(ToolsView);
    await flushPromises();
    expect(view.get('[data-testid="video-frame-preview"]').attributes('src'))
      .toBe('http://127.0.0.1:8760/api/v1/assets/ref_1/frames/abcdef?exp=1&sig=test');
    video.image = 'D:/another.jpg';
    await flushPromises();
    expect(view.find('[data-testid="video-frame-preview"]').exists()).toBe(false);
    view.unmount();
  });

  it.each([
    ['16:9', 1920, 1080], ['9:16', 1080, 1920], ['1:1', 720, 720], ['', 320, 256],
  ])('参考片画幅 %s 按实际比例带入；切换分镜清理旧的未找到状态', (expected, width, height) => {
    const replicate = useReplicateStore();
    replicate.referenceAssetId = 'ref_1';
    useAssetStore().assets = [apiClient.normalizeAsset({ asset_id: 'ref_1', width, height })];
    const video = useVideoGenerationStore();
    video.trackingMissing = true;
    video.prepareShot(shot);
    expect(video.aspect).toBe(expected);
    expect(video.trackingMissing).toBe(false);
  });

  it.each(['prompt', 'duration', 'image', 'kind', 'outputPath', 'aspect', 'resolution'] as const)(
    '修改 %s 后重新确认费用', (field) => {
      const video = useVideoGenerationStore();
      video.feeConfirmed = true;
      if (field === 'duration') video.duration = 10;
      else if (field === 'kind') video.kind = 'i2v';
      else video[field] = 'changed';
      expect(video.feeConfirmed).toBe(false);
    });

  it('分镜入口→r2v发单→排队→完成→素材预览→填回分镜', async () => {
    const fetch = fixture();
    const replicate = useReplicateStore();
    replicate.referenceAssetId = 'ref_1';
    replicate.shots = [{ ...shot }];
    const editor = mount(ShotMappingEditor);
    await editor.get('[data-testid="generate-shot-shot_001"]').trigger('click');
    expect(useAppStore().currentView).toBe('tools');
    const view = mount(ToolsView);
    await flushPromises();
    expect(view.get('[data-testid="video-shot-target"]').text()).toContain('3.0');
    const video = useVideoGenerationStore();
    video.kind = 'r2v';
    await flushPromises();
    video.prompt = '书本翻页，镜头缓慢推进';
    video.image = 'D:/reference/book.png';
    await flushPromises();
    expect(view.get('[data-testid="video-submit"]').attributes('disabled')).toBeDefined();
    await view.get('[data-testid="video-fee-confirm"]').setValue(true);
    await view.get('[data-testid="video-submit"]').trigger('click');
    await flushPromises();
    const submitted = fetch.mock.calls.find(([url]) => String(url).endsWith('/video/gen'))!;
    const payload = JSON.parse(String(submitted[1]?.body));
    expect(payload).toMatchObject({ kind: 'r2v', ref_image: 'D:/reference/book.png', duration: 3 });
    expect(payload).not.toHaveProperty('image');
    expect(payload.out).toMatch(/^D:\/output\/jiuri-video-.+\.mp4$/);
    expect((submitted[1]?.headers as Record<string, string>).Authorization).toBe('Bearer test-token');
    expect(video.active).toBe(true);
    expect(view.get('[data-testid="video-job-status"]').text()).toContain('排队中');
    expect(view.find('[data-testid="video-output"]').exists()).toBe(false);
    await video.submit();
    expect(paths.filter((path) => path === 'POST /api/v1/video/gen')).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(1500);
    await flushPromises();
    expect(video.active).toBe(false);
    expect(view.get('[data-testid="video-job-status"]').text()).toContain('生成完成');
    await view.get('[data-testid="video-output"] .btn-secondary').trigger('click');
    await flushPromises();
    expect(view.get('video').attributes('src')).toBe('http://127.0.0.1:8760/signed/generated.mp4');
    await view.get('[data-testid="video-apply-shot"]').trigger('click');
    await flushPromises();
    expect(replicate.shots[0]).toMatchObject({ source_asset_id: 'generated_1', source_end_seconds: 3 });
    expect(replicate.subMode).toBe('quick');
    expect(useAppStore().currentView).toBe('replicate');
    expect(useAssetStore().assets).toHaveLength(1);
    view.unmount(); editor.unmount();
  });

  it('AI镜头没有真实素材项时，保留已确认的复刻提示词和画面描述', () => {
    const shotResult = { shot_id: shot.shot_id, start: 0, end: 3, needs_confirmation: true,
      description: '手指翻开书页，桌面柔光', material: { items: [] },
      replication_hint: { video_prompt: '镜头推进，书页翻到下一页' } };
    const result = { reference_asset_id: 'ref_1', state: 'partial' as const,
      confirmation: { confirmed_shot_ids: [shot.shot_id] }, shots: [shotResult] };
    expect(shotGenerationDraft(shot, 'ref_1', result).prompt).toBe('镜头推进，书页翻到下一页');
    expect(shotGenerationDraft(shot, 'ref_1', { ...result, confirmation: {} }).prompt).toBe('');
    expect(shotGenerationDraft(shot, 'ref_1', { ...result,
      shots: [{ ...shotResult, replication_hint: {} }] }).prompt).toContain('手指翻开书页');
  });

  it('离线分析只有测量数据时提示补填主体，费用确认后仍需填写提示词', () => {
    const result = { reference_asset_id: 'ref_1', state: 'partial' as const,
      confirmation: { confirmed_shot_ids: [shot.shot_id] },
      shots: [{ shot_id: shot.shot_id, start: 0, end: 3, needs_confirmation: true,
        material: { items: [] }, visual: { camera: { motion: '移动机位' } } }] };
    const draft = shotGenerationDraft(shot, 'ref_1', result);
    expect(draft.prompt).toBe('');
    expect(draft.note).toContain('未提供主体与动作');
    const replicate = useReplicateStore();
    replicate.referenceAssetId = 'ref_1'; replicate.shots = [{ ...shot }];
    useAnalysisStore().currentResult = result;
    const video = useVideoGenerationStore();
    video.prepareShot(replicate.shots[0]);
    video.feeConfirmed = true;
    expect(video.canSubmit).toBe(false);
  });

  it('查询失败保留任务编号，仅重查进度；服务端失败呈现原因', async () => {
    fixture();
    const video = useVideoGenerationStore();
    video.prompt = 'test'; video.feeConfirmed = true;
    await video.submit();
    const check = vi.spyOn(legacyApi, 'getJob').mockRejectedValueOnce(new Error('connection lost'));
    await video.refresh();
    expect(video.jobId).toBe('job_video_1');
    expect(video.active).toBe(true);
    expect(video.trackingError).toContain('connection lost');
    check.mockResolvedValueOnce({ id: video.jobId, state: 'failed', error: '模型不支持该分辨率',
      outputs: [] } as any);
    await video.refresh();
    expect(video.error).toBe('模型不支持该分辨率');
    expect(video.active).toBe(false);
    expect(paths.filter((path) => path === 'POST /api/v1/video/gen')).toHaveLength(1);
  });

  it('真实百分比为 1 时显示 1%，运行中的视频不显示取消排队', async () => {
    fixture();
    const video = useVideoGenerationStore();
    video.jobId = 'job_video_1';
    video.job = { id: video.jobId, status: 'running', state: 'running', progress: 1 } as any;
    vi.spyOn(legacyApi, 'getJob').mockResolvedValue(video.job!);
    const view = mount(ToolsView);
    await flushPromises();
    expect(video.progress).toBe(1);
    expect(view.text()).toContain('模型已接单');
    expect(view.text()).not.toContain('取消排队');
    view.unmount();
  });

  it.each(['changed', 'short'])('目标分镜已改或视频过短时保留原映射：%s', async (reason) => {
    fixture();
    const replicate = useReplicateStore();
    replicate.referenceAssetId = 'ref_1'; replicate.shots = [{ ...shot }];
    const video = useVideoGenerationStore();
    video.prepareShot(replicate.shots[0]); video.prompt = 'test'; video.feeConfirmed = true;
    await video.submit(); await video.refresh();
    if (reason === 'changed') replicate.shots[0].source_asset_id = 'manual_selection';
    else {
      const asset = apiClient.normalizeAsset({ asset_id: 'short', path: output, duration: 1 });
      useAssetStore().assets = [asset];
    }
    await video.importOutput(output, true);
    expect(replicate.shots[0].source_asset_id).toBe(reason === 'changed' ? 'manual_selection' : '');
    expect(useAppStore().toasts.slice(-1)[0]?.type).toBe('error');
    expect(useAssetStore().assets).toHaveLength(1);
  });

  it('任务记录没有分镜目标时，刷新后恢复任务查询', async () => {
    localStorage.setItem('jiuri_video_generation_job', 'job_video_1');
    fixture();
    const video = useVideoGenerationStore();
    await video.refresh();
    expect(video.active).toBe(true);
    expect(video.target).toBeNull();
    expect(paths).toEqual(['GET /api/v1/legacy/jobs/job_video_1']);
  });

  it('刷新后恢复分镜草稿和生成目标，读取签名素材再回填', async () => {
    fixture();
    const replicate = useReplicateStore();
    replicate.referenceAssetId = 'ref_1';
    replicate.shots = [{ ...shot }];
    replicate.subMode = 'quick'; replicate.outputDir = 'D:/用户成片';
    replicate.options.width = 720;
    const video = useVideoGenerationStore();
    video.prepareShot(replicate.shots[0]); video.prompt = '书本翻页'; video.feeConfirmed = true;
    await video.submit();
    expect(localStorage.getItem(REPLICATE_DRAFT_KEY)).toBeTruthy();
    expect(localStorage.getItem(VIDEO_TARGET_KEY)).toBeTruthy();
    setActivePinia(createPinia());
    const restored = useReplicateStore();
    const generation = useVideoGenerationStore();
    expect(restored.shots).toEqual([shot]);
    expect(restored.options.width).toBe(720);
    expect(restored.outputDir).toBe('D:/用户成片');
    expect(generation.target?.shot).toEqual(shot);
    expect(generation.feeConfirmed).toBe(false);
    await restored.restoreDraftAssets();
    expect(restored.referenceAsset?.media_url).toBe('http://127.0.0.1:8760/signed/reference.mp4');
    await generation.refresh();
    await generation.importOutput(output, true);
    expect(restored.shots[0].source_asset_id).toBe('generated_1');
    expect(generation.target).toBeNull();
    expect(localStorage.getItem(VIDEO_TARGET_KEY)).toBeNull();
    expect(paths.filter(path => path === 'POST /api/v1/video/gen')).toHaveLength(1);
  });

  it('未提交的生成草稿刷新后可继续编辑，费用确认重新勾选', async () => {
    fixture();
    const replicate = useReplicateStore();
    replicate.referenceAssetId = 'ref_1'; replicate.shots = [{ ...shot }];
    const video = useVideoGenerationStore();
    video.prepareShot(shot);
    video.kind = 'i2v'; video.prompt = '书本翻页，镜头推进'; video.image = 'D:/参考首帧.jpg';
    video.duration = 8; video.aspect = '9:16'; video.resolution = '1080P'; video.outputPath = 'D:/视频.mp4';
    video.feeConfirmed = true;
    setActivePinia(createPinia());
    const restored = useVideoGenerationStore();
    expect(restored).toMatchObject({ kind: 'i2v', prompt: '书本翻页，镜头推进',
      image: 'D:/参考首帧.jpg', duration: 8, aspect: '9:16', resolution: '1080P',
      outputPath: 'D:/视频.mp4', feeConfirmed: false });
    vi.spyOn(apiClient, 'resolveHypitAvailability').mockResolvedValue({ ok: false } as any);
    const view = mount(ReplicateView, { global: { stubs: {
      HypitWizard: true, HypitMoreMenu: true, HypitStatusBanner: true, HypitAboutDialog: true,
    } } });
    await flushPromises();
    expect(view.get('[data-testid="replicate-resume-video"]').text()).toBe('继续本镜生成');
    expect(restored.canSubmit).toBe(false);
    expect(paths.some(path => path === 'POST /api/v1/video/gen')).toBe(false);
    view.unmount();
  });

  it('恢复后的目标分镜已改时保留用户映射', async () => {
    fixture();
    const replicate = useReplicateStore();
    replicate.referenceAssetId = 'ref_1'; replicate.shots = [{ ...shot }];
    const video = useVideoGenerationStore();
    video.prepareShot(replicate.shots[0]); video.prompt = '书本'; video.feeConfirmed = true;
    await video.submit();
    replicate.updateShot(shot.shot_id, { source_asset_id: 'manual_selection' });
    setActivePinia(createPinia());
    const restored = useReplicateStore(); const generation = useVideoGenerationStore();
    await generation.refresh(); await generation.importOutput(output, true);
    expect(restored.shots[0].source_asset_id).toBe('manual_selection');
    expect(useAppStore().toasts.at(-1)?.title).toBe('使用生成视频失败');
  });

  it('损坏草稿与目标记录使用默认值；素材读取失败保留草稿供重试', async () => {
    localStorage.setItem(REPLICATE_DRAFT_KEY, '{');
    localStorage.setItem(VIDEO_TARGET_KEY, JSON.stringify({ referenceId: 'ref_1', shot: {} }));
    const replicate = useReplicateStore(); const video = useVideoGenerationStore();
    expect(replicate.referenceAssetId).toBeNull(); expect(video.target).toBeNull();
    replicate.referenceAssetId = 'ref_1'; replicate.shots = [{ ...shot }];
    const get = vi.spyOn(apiClient, 'getAsset').mockRejectedValueOnce(new ApiError('missing', 404));
    await replicate.restoreDraftAssets();
    expect(replicate.restoreError).toContain('1 个草稿素材读取失败');
    expect(replicate.shots).toEqual([shot]);
    get.mockResolvedValueOnce(apiClient.normalizeAsset({ asset_id: 'ref_1' }));
    await replicate.restoreDraftAssets();
    expect(replicate.restoreError).toBe('');
    expect(replicate.referenceAsset?.id).toBe('ref_1');
  });

  it('刷新后可从复刻页进入已有视频任务，继续查询', async () => {
    localStorage.setItem('jiuri_video_generation_job', 'job_video_1');
    fixture();
    vi.spyOn(apiClient, 'resolveHypitAvailability').mockResolvedValue({ ok: false } as any);
    const view = mount(ReplicateView, { global: { stubs: {
      HypitWizard: true, HypitMoreMenu: true, HypitStatusBanner: true, HypitAboutDialog: true,
    } } });
    await flushPromises();
    expect(view.get('[data-testid="replicate-resume-video"]').text()).toBe('查看视频生成任务');
    await view.get('[data-testid="replicate-resume-video"]').trigger('click');
    expect(useAppStore().currentView).toBe('tools');
    expect(paths.some(path => path === 'POST /api/v1/video/gen')).toBe(false);
    view.unmount();
  });

  it('提交响应丢失后以原参数和请求编号恢复', async () => {
    fixture();
    const submit = vi.spyOn(legacyApi, 'videoGen')
      .mockRejectedValueOnce(new ApiError('timeout', 0, 'NETWORK_ERROR'))
      .mockResolvedValueOnce({ job_id: 'job_video_1', duplicate: true });
    const video = useVideoGenerationStore();
    video.prompt = '书本'; video.feeConfirmed = true;
    await video.submit();
    expect(video.pendingRequest?.client_request_id).toBeTruthy();
    expect(video.busy).toBe(true);
    const original = JSON.stringify(submit.mock.calls[0][0]);
    await video.submit();
    expect(submit).toHaveBeenCalledTimes(1);
    await video.recoverSubmission();
    expect(JSON.stringify(submit.mock.calls[1][0])).toBe(original);
    expect(video.jobId).toBe('job_video_1');
    expect(video.pendingRequest).toBeNull();
    expect(localStorage.getItem('jiuri_video_generation_pending')).toBeNull();
  });

  it.each([false, true])('已接单后任务编号保存失败仍跟踪原任务：清理旧编号失败=%s', async (removeFails) => {
    fixture();
    const replicate = useReplicateStore();
    replicate.referenceAssetId = 'ref_1'; replicate.shots = [{ ...shot }];
    const video = useVideoGenerationStore();
    video.prepareShot(replicate.shots[0]);
    const originalTarget = video.target;
    video.prompt = '书本翻页'; video.outputPath = 'D:/output/new.mp4'; video.feeConfirmed = true;
    const setItem = Storage.prototype.setItem;
    const removeItem = Storage.prototype.removeItem;
    let accepted = false;
    const videoGen = legacyApi.videoGen.bind(legacyApi);
    const submit = vi.spyOn(legacyApi, 'videoGen').mockImplementation(async payload => {
      const result = await videoGen(payload);
      accepted = true;
      setItem.call(localStorage, 'jiuri_video_generation_job', 'old_job');
      return result;
    });
    const getJob = vi.spyOn(legacyApi, 'getJob');
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key, value) {
      if (accepted && key === 'jiuri_video_generation_job') throw new DOMException('full', 'QuotaExceededError');
      setItem.call(this, key, value);
    });
    vi.spyOn(Storage.prototype, 'removeItem').mockImplementation(function (this: Storage, key) {
      if (accepted && key === 'jiuri_video_generation_job' && removeFails) throw new DOMException('blocked', 'SecurityError');
      removeItem.call(this, key);
    });
    await video.submit();
    expect(video.jobId).toBe('job_video_1');
    expect(video.pendingRequest).toBeNull();
    expect(video.error).toBe('');
    expect(video.target).toBe(originalTarget);
    expect(video.feeConfirmed).toBe(false);
    expect(localStorage.getItem('jiuri_video_generation_pending')).toBeNull();
    expect(localStorage.getItem('jiuri_video_generation_job')).toBe(removeFails ? 'old_job' : null);
    expect(getJob).toHaveBeenCalledWith('job_video_1');
    expect(useAppStore().toasts.at(-1)).toMatchObject({ type: 'warning', title: '任务恢复记录保存失败', duration: 0 });
    expect(useAppStore().toasts.at(-1)?.message).toContain('保持页面打开');
    expect(useAppStore().toasts.at(-1)?.message).toContain('出片监视器');
    await video.refresh();
    expect(video.state).toBe('done');
    expect(video.busy).toBe(false);
    expect(video.outputs).toEqual([output]);
    expect(video.target).toBe(originalTarget);
    await video.recoverSubmission();
    expect(submit).toHaveBeenCalledTimes(1);
    expect(paths.filter(path => path === 'POST /api/v1/video/gen')).toHaveLength(1);
  });

  it.each([false, true])('已接单后待提交记录删除失败仍跟踪原任务：覆盖旧记录失败=%s', async (overwriteFails) => {
    fixture();
    const replicate = useReplicateStore();
    replicate.referenceAssetId = 'ref_1'; replicate.shots = [{ ...shot }];
    const video = useVideoGenerationStore();
    video.prepareShot(replicate.shots[0]);
    const originalTarget = video.target;
    video.prompt = '书本翻页'; video.feeConfirmed = true;
    const setItem = Storage.prototype.setItem;
    const removeItem = Storage.prototype.removeItem;
    let accepted = false;
    const videoGen = legacyApi.videoGen.bind(legacyApi);
    const submit = vi.spyOn(legacyApi, 'videoGen').mockImplementation(async payload => {
      const result = await videoGen(payload);
      accepted = true;
      return result;
    });
    const getJob = vi.spyOn(legacyApi, 'getJob');
    vi.spyOn(Storage.prototype, 'removeItem').mockImplementation(function (this: Storage, key) {
      if (accepted && key === 'jiuri_video_generation_pending') throw new DOMException('blocked', 'SecurityError');
      removeItem.call(this, key);
    });
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key, value) {
      if (accepted && key === 'jiuri_video_generation_pending' && overwriteFails) throw new DOMException('full', 'QuotaExceededError');
      setItem.call(this, key, value);
    });
    await video.submit();
    expect(video.jobId).toBe('job_video_1');
    expect(video.pendingRequest).toBeNull();
    expect(video.error).toBe('');
    expect(video.target).toBe(originalTarget);
    expect(video.feeConfirmed).toBe(false);
    expect(localStorage.getItem('jiuri_video_generation_job')).toBe('job_video_1');
    const persistedPending = localStorage.getItem('jiuri_video_generation_pending');
    expect(JSON.parse(persistedPending || 'null') === null).toBe(!overwriteFails);
    expect(getJob).toHaveBeenCalledWith('job_video_1');
    expect(useAppStore().toasts.at(-1)).toMatchObject({ type: 'warning', title: '任务恢复记录保存失败', duration: 0 });
    expect(useAppStore().toasts.at(-1)?.message).toContain('保持页面打开');
    await video.refresh();
    expect(video.state).toBe('done');
    expect(video.busy).toBe(false);
    expect(video.outputs).toEqual([output]);
    expect(video.target).toBe(originalTarget);
    await video.recoverSubmission();
    expect(submit).toHaveBeenCalledTimes(1);
    expect(paths.filter(path => path === 'POST /api/v1/video/gen')).toHaveLength(1);
    if (!overwriteFails) {
      setActivePinia(createPinia());
      const restored = useVideoGenerationStore();
      expect(restored.jobId).toBe('job_video_1');
      expect(restored.pendingRequest).toBeNull();
    }
  });

  it('模型参数拒绝后允许修改表单，重新确认费用再提交', async () => {
    fixture();
    vi.spyOn(legacyApi, 'videoGen').mockRejectedValueOnce(new ApiError('图片路径无效', 400));
    const video = useVideoGenerationStore();
    video.prompt = 'test'; video.feeConfirmed = true;
    await video.submit();
    expect(video.busy).toBe(false);
    expect(video.error).toBe('图片路径无效');
    expect(video.feeConfirmed).toBe(false);
  });

  it('模型时长限制提交前可见，选择支持时长后重新确认', async () => {
    fixture();
    vi.spyOn(legacyApi, 'videoCapability').mockResolvedValue({ ready: true, duration_values: [6, 10],
      duration_note: '当前模型支持 6 / 10 秒；生成后按原分镜长度裁切' });
    const replicate = useReplicateStore();
    replicate.referenceAssetId = 'ref_1'; replicate.shots = [{ ...shot }];
    const video = useVideoGenerationStore();
    video.prepareShot(shot);
    video.prompt = '书本'; video.duration = 2; video.feeConfirmed = true;
    await video.submit();
    expect(video.error).toContain('6 / 10 秒');
    expect(paths.some(path => path === 'POST /api/v1/video/gen')).toBe(false);
    const view = mount(ToolsView);
    await flushPromises();
    expect(view.get('[data-testid="video-duration-error"]').text()).toContain('6 / 10 秒');
    expect(view.get('[data-testid="video-submit"]').attributes('disabled')).toBeDefined();
    await view.get('[data-testid="video-use-supported-duration"]').trigger('click');
    expect(video.duration).toBe(6); expect(video.feeConfirmed).toBe(false);
    expect(view.find('[data-testid="video-duration-error"]').exists()).toBe(false);
    view.unmount();
  });

  it('历史已清理时停止恢复，核查后清记录不会提交模型任务', async () => {
    fixture();
    const submit = vi.spyOn(legacyApi, 'videoGen')
      .mockRejectedValueOnce(new ApiError('timeout', 0))
      .mockRejectedValueOnce(new ApiError('原任务历史已清理', 410));
    const video = useVideoGenerationStore();
    video.prompt = '书本'; video.feeConfirmed = true;
    await video.submit(); await video.recoverSubmission();
    expect(video.error).toBe('原任务历史已清理');
    expect(video.busy).toBe(true);
    await video.recoverSubmission();
    expect(submit).toHaveBeenCalledTimes(2);
    video.acknowledgePending();
    expect(video.busy).toBe(false);
    expect(video.feeConfirmed).toBe(false);
    expect(submit).toHaveBeenCalledTimes(2);
  });

  it('选择1080P后按所选档读取时长，改为6秒并以原分辨率提交恢复', async () => {
    fixture();
    const capability = vi.spyOn(legacyApi, 'videoCapability').mockImplementation(async (_kind, resolution) => ({
      ready: true, idempotent_submission: true, resolution_values: ['768P', '1080P'],
      default_resolution: '768P', duration_values: resolution === '1080P' ? [6] : [6, 10],
      duration_note: resolution === '1080P' ? '1080P支持6秒' : '768P支持6 / 10秒',
    }));
    const submit = vi.spyOn(legacyApi, 'videoGen')
      .mockRejectedValueOnce(new ApiError('timeout', 0))
      .mockResolvedValueOnce({ job_id: 'job_video_1', duplicate: true });
    const video = useVideoGenerationStore();
    video.kind = 'i2v'; video.prompt = '书本翻页'; video.image = 'D:/book.jpg'; video.duration = 10;
    const view = mount(ToolsView);
    await flushPromises();
    await view.findAll('[role="tab"]').find(tab => tab.text() === '视频生成')!.trigger('click');
    await flushPromises();
    expect(view.get('[data-testid="video-resolution"]').text()).toContain('模型默认（768P）');
    await view.get('[data-testid="video-fee-confirm"]').setValue(true);
    await view.get('[data-testid="video-resolution"]').setValue('1080P');
    await flushPromises();
    expect(video.feeConfirmed).toBe(false);
    expect(capability).toHaveBeenLastCalledWith('i2v', '1080P');
    expect(view.get('[data-testid="video-duration-error"]').text()).toContain('1080P支持6秒');
    await view.get('[data-testid="video-use-supported-duration"]').trigger('click');
    expect(video.duration).toBe(6);
    await view.get('[data-testid="video-fee-confirm"]').setValue(true);
    await view.get('[data-testid="video-submit"]').trigger('click');
    await flushPromises();
    expect(submit.mock.calls[0][0]).toMatchObject({ resolution: '1080P', duration: 6 });
    const pending = JSON.stringify(submit.mock.calls[0][0]);
    setActivePinia(createPinia());
    const recovered = useVideoGenerationStore();
    expect(recovered.resolution).toBe('1080P');
    await recovered.recoverSubmission();
    expect(JSON.stringify(submit.mock.calls[1][0])).toBe(pending);
    view.unmount();
  });

  it('默认分辨率省略出站字段，未知服务可按服务商填写', async () => {
    fixture();
    const video = useVideoGenerationStore();
    video.prompt = '书本'; video.feeConfirmed = true;
    const submit = vi.spyOn(legacyApi, 'videoGen').mockRejectedValue(new ApiError('图片无效', 400));
    await video.submit();
    expect(submit.mock.calls[0][0]).not.toHaveProperty('resolution');
    const view = mount(ToolsView);
    await flushPromises();
    await view.findAll('[role="tab"]').find(tab => tab.text() === '视频生成')!.trigger('click');
    await flushPromises();
    expect(view.get('[data-testid="video-resolution"]').element.tagName).toBe('INPUT');
    await view.get('[data-testid="video-resolution"]').setValue('custom-quality');
    await flushPromises();
    video.feeConfirmed = true;
    await video.submit();
    expect(submit.mock.calls[1][0]).toMatchObject({ resolution: 'custom-quality' });
    view.unmount();
  });

  it('服务端判定分辨率不支持时页面与store均阻止提交', async () => {
    fixture();
    vi.spyOn(legacyApi, 'videoCapability').mockResolvedValue({ ready: true,
      resolution_values: ['768P'], default_resolution: '768P', resolution_error: '当前模型不支持1080P' });
    const video = useVideoGenerationStore();
    video.resolution = '1080P'; video.prompt = '书本'; video.feeConfirmed = true;
    await video.submit();
    expect(paths.some(path => path === 'POST /api/v1/video/gen')).toBe(false);
    expect(video.error).toContain('不支持1080P');
    const view = mount(ToolsView);
    await flushPromises();
    await view.findAll('[role="tab"]').find(tab => tab.text() === '视频生成')!.trigger('click');
    await flushPromises();
    expect(view.get('[data-testid="video-resolution-error"]').text()).toContain('不支持1080P');
    expect(view.get('[data-testid="video-submit"]').attributes('disabled')).toBeDefined();
    expect((view.get('[data-testid="video-resolution"]').element as HTMLSelectElement).value).toBe('1080P');
    view.unmount();
  });

  it('提交前切换了模型档案时更新摘要并撤销旧费用确认', async () => {
    fixture();
    const capability = vi.spyOn(legacyApi, 'videoCapability')
      .mockResolvedValueOnce({ ready: true, profile: '原档案', model: '原模型' })
      .mockResolvedValue({ ready: true, profile: '新档案', model: '新模型' });
    const video = useVideoGenerationStore();
    video.prompt = '书本';
    const view = mount(ToolsView);
    await flushPromises();
    await view.findAll('[role="tab"]').find(tab => tab.text() === '视频生成')!.trigger('click');
    await view.get('[data-testid="video-fee-confirm"]').setValue(true);
    await video.submit();
    await flushPromises();
    expect(capability).toHaveBeenCalledTimes(2);
    expect(video.feeConfirmed).toBe(false);
    expect(video.error).toContain('模型已变化');
    expect(paths.some(path => path === 'POST /api/v1/video/gen')).toBe(false);
    expect(view.get('[data-testid="video-model-summary"]').text()).toContain('新模型');
    await view.get('[data-testid="video-fee-confirm"]').setValue(true);
    await video.submit();
    expect(paths.filter(path => path === 'POST /api/v1/video/gen')).toHaveLength(1);
    view.unmount();
  });

  it('能力查询等待期间修改分辨率会撤销确认并阻止这次提交', async () => {
    fixture();
    let finish!: (value: Record<string, unknown>) => void;
    vi.spyOn(legacyApi, 'videoCapability').mockImplementation(() => new Promise(resolve => { finish = resolve; }));
    const video = useVideoGenerationStore();
    video.prompt = '书本'; video.resolution = '768P'; video.feeConfirmed = true;
    const pending = video.submit();
    video.resolution = '1080P';
    finish({ ready: true, duration_values: [6, 10] });
    await pending;
    expect(paths.some(path => path === 'POST /api/v1/video/gen')).toBe(false);
    expect(video.error).toContain('重新确认');
  });

  it('读取输出目录期间修改参数也不会发出未校验请求', async () => {
    fixture();
    let finish!: (value: any) => void;
    vi.spyOn(apiClient, 'getSettings').mockImplementation(() => new Promise(resolve => { finish = resolve; }));
    const video = useVideoGenerationStore();
    video.prompt = '书本'; video.resolution = '768P'; video.feeConfirmed = true;
    const pending = video.submit();
    await flushPromises();
    video.resolution = '1080P'; video.duration = 10; video.feeConfirmed = true;
    finish({ output_dir: 'D:/output' });
    await pending;
    expect(paths.some(path => path === 'POST /api/v1/video/gen')).toBe(false);
    expect(video.error).toContain('重新确认');
  });

  it('恢复未入队请求携带原档案签名，变档冲突保留pending且不创建新请求', async () => {
    fixture();
    vi.spyOn(legacyApi, 'videoCapability').mockResolvedValue({ ready: true, profile: 'original',
      model: 'model-a', idempotent_submission: true, provider_signature: 'original-signature' });
    const submit = vi.spyOn(legacyApi, 'videoGen')
      .mockRejectedValueOnce(new ApiError('timeout', 0))
      .mockRejectedValueOnce(new ApiError('视频模型档案已变化，请恢复原服务后重试', 409));
    const video = useVideoGenerationStore();
    video.prompt = '书本'; video.feeConfirmed = true;
    await video.submit();
    expect(submit.mock.calls[0][0]).toHaveProperty('provider_signature', 'original-signature');
    setActivePinia(createPinia());
    const recovered = useVideoGenerationStore();
    await recovered.recoverSubmission();
    expect(submit.mock.calls[1][0]).toEqual(submit.mock.calls[0][0]);
    expect(recovered.error).toContain('恢复原服务');
    expect(recovered.pendingRequest).not.toBeNull();
    expect(recovered.feeConfirmed).toBe(false);
  });

  it('旧引擎恢复前比对原档案，变化时停止重发', async () => {
    fixture();
    vi.spyOn(legacyApi, 'videoCapability')
      .mockResolvedValueOnce({ ready: true, profile: 'original', model: 'model-a', idempotent_submission: true })
      .mockResolvedValue({ ready: true, profile: 'changed', model: 'model-b', idempotent_submission: true });
    const submit = vi.spyOn(legacyApi, 'videoGen').mockRejectedValue(new ApiError('timeout', 0));
    const video = useVideoGenerationStore();
    video.prompt = '书本'; video.feeConfirmed = true;
    await video.submit();
    setActivePinia(createPinia());
    const recovered = useVideoGenerationStore();
    await recovered.recoverSubmission();
    expect(submit).toHaveBeenCalledTimes(1);
    expect(recovered.error).toContain('恢复原服务');
    expect(recovered.pendingRequest).not.toBeNull();
  });

  it.each([false, true])('再次提交等待能力信息时阻止旧结果导入：回填=%s', async (applyToShot) => {
    fixture();
    const replicate = useReplicateStore();
    replicate.referenceAssetId = 'ref_1'; replicate.shots = [{ ...shot }];
    const video = useVideoGenerationStore();
    const assets = useAssetStore();
    video.prepareShot(replicate.shots[0]);
    const originalTarget = video.target;
    video.jobId = 'old_job';
    video.job = { id: 'old_job', state: 'done', outputs: [output] } as any;
    video.prompt = '重新生成书本翻页'; video.outputPath = 'D:/output/new.mp4';
    video.feeConfirmed = true;
    let release!: (value: Record<string, unknown>) => void;
    vi.spyOn(legacyApi, 'videoCapability').mockImplementation(() => new Promise(resolve => { release = resolve; }));
    vi.spyOn(legacyApi, 'videoGen').mockResolvedValue({ job_id: 'new_job' });
    vi.spyOn(legacyApi, 'getJob').mockResolvedValue({ id: 'new_job', state: 'done',
      outputs: ['D:/output/new.mp4'] } as any);
    const importPaths = vi.spyOn(assets, 'importFromPaths').mockImplementation(async paths => {
      assets.assets.push(apiClient.normalizeAsset({ asset_id: paths[0] === output ? 'old_asset' : 'new_asset',
        path: paths[0], duration: 6 }));
      return true;
    });
    const submitting = video.submit();
    expect(video.submitting).toBe(true);
    await video.importOutput(output, applyToShot);
    const during = { calls: importPaths.mock.calls.length, target: video.target,
      mapping: replicate.shots[0].source_asset_id };
    release({ ready: true, profile: 'local-fixture', idempotent_submission: true });
    await submitting;
    expect(during.calls).toBe(0);
    expect(during.target).toBe(originalTarget);
    expect(during.mapping).toBe('');
    expect(video.jobId).toBe('new_job');
    expect(video.target).toBe(originalTarget);
    await video.importOutput('D:/output/new.mp4', true);
    expect(replicate.shots[0].source_asset_id).toBe('new_asset');
    expect(video.target).toBeNull();
    expect(importPaths).toHaveBeenCalledTimes(1);
  });

  it('再次提交期间旧结果的导入与回填按钮禁用，提交结束后恢复', async () => {
    fixture();
    const replicate = useReplicateStore();
    replicate.referenceAssetId = 'ref_1'; replicate.shots = [{ ...shot }];
    const video = useVideoGenerationStore();
    video.prepareShot(replicate.shots[0]);
    video.jobId = 'job_video_1';
    video.job = { id: 'job_video_1', state: 'done', outputs: [output] } as any;
    video.prompt = '重新生成书本翻页'; video.outputPath = 'D:/output/new.mp4';
    const view = mount(ToolsView);
    await flushPromises();
    let release!: (value: Record<string, unknown>) => void;
    vi.spyOn(legacyApi, 'videoCapability').mockImplementation(() => new Promise(resolve => { release = resolve; }));
    video.feeConfirmed = true;
    const submitting = video.submit();
    await flushPromises();
    const disabledDuringSubmit = view.findAll('[data-testid="video-output"] button')
      .map(button => button.attributes('disabled') !== undefined);
    release({ ready: true, profile: 'local-fixture', idempotent_submission: true });
    await submitting;
    await video.refresh();
    await flushPromises();
    expect(disabledDuringSubmit).toEqual([true, true]);
    expect(view.findAll('[data-testid="video-output"] button')
      .every(button => button.attributes('disabled') === undefined)).toBe(true);
    view.unmount();
  });

  it('视频回填等待素材导入期间保持原分镜与任务，完成后才开放下一镜', async () => {
    const replicate = useReplicateStore();
    const second = { ...shot, shot_id: 'shot_002', reference_start_seconds: 3, reference_end_seconds: 6 };
    replicate.referenceAssetId = 'ref_1';
    replicate.shots = [{ ...shot }, second];
    const video = useVideoGenerationStore();
    const assets = useAssetStore();
    video.prepareShot(replicate.shots[0]);
    video.jobId = 'job_original';
    video.job = { id: 'job_original', status: 'done', outputs: [output] } as any;
    let finishImport!: () => void;
    vi.spyOn(assets, 'importFromPaths').mockImplementation(() => new Promise(resolve => {
      finishImport = () => {
        assets.assets.push(apiClient.normalizeAsset({ asset_id: 'generated_original', path: output, duration: 6 }));
        resolve(true);
      };
    }));
    const importing = video.importOutput(output, true);
    video.prepareShot(second);
    const targetWhileImporting = video.target?.shot.shot_id;
    const jobWhileImporting = video.jobId;
    finishImport();
    await importing;
    expect(targetWhileImporting).toBe('shot_001');
    expect(jobWhileImporting).toBe('job_original');
    expect(replicate.shots[0].source_asset_id).toBe('generated_original');
    expect(replicate.shots[1].source_asset_id).toBe('');
    video.prepareShot(replicate.shots[1]);
    expect(video.target?.shot.shot_id).toBe('shot_002');
  });

  it('素材导入等待时原分镜被手动修改，完成后保留新映射和生成视频', async () => {
    const replicate = useReplicateStore();
    replicate.referenceAssetId = 'ref_1'; replicate.shots = [{ ...shot }];
    const video = useVideoGenerationStore();
    const assets = useAssetStore();
    video.prepareShot(replicate.shots[0]);
    video.jobId = 'job_original';
    video.job = { id: 'job_original', status: 'done', outputs: [output] } as any;
    let finishImport!: () => void;
    vi.spyOn(assets, 'importFromPaths').mockImplementation(() => new Promise(resolve => {
      finishImport = () => {
        assets.assets.push(apiClient.normalizeAsset({ asset_id: 'generated_original', path: output, duration: 6 }));
        resolve(true);
      };
    }));
    const importing = video.importOutput(output, true);
    replicate.updateShot('shot_001', { source_asset_id: 'manual_selection' });
    finishImport();
    await importing;
    expect(replicate.shots[0].source_asset_id).toBe('manual_selection');
    expect(assets.assets.some(asset => asset.path === output)).toBe(true);
    expect(useAppStore().toasts.at(-1)?.title).toBe('使用生成视频失败');
  });

  it('导入等待时目标记录被替换，旧操作保留新目标并只导入素材', async () => {
    const replicate = useReplicateStore();
    const second = { ...shot, shot_id: 'shot_002', reference_start_seconds: 3, reference_end_seconds: 6 };
    replicate.referenceAssetId = 'ref_1'; replicate.shots = [{ ...shot }, second];
    const video = useVideoGenerationStore();
    const assets = useAssetStore();
    video.prepareShot(replicate.shots[0]);
    video.jobId = 'job_original';
    video.job = { id: 'job_original', status: 'done', outputs: [output] } as any;
    let finishImport!: () => void;
    vi.spyOn(assets, 'importFromPaths').mockImplementation(() => new Promise(resolve => {
      finishImport = () => {
        assets.assets.push(apiClient.normalizeAsset({ asset_id: 'generated_original', path: output, duration: 6 }));
        resolve(true);
      };
    }));
    const importing = video.importOutput(output, true);
    video.target = { referenceId: 'ref_1', shot: { ...second } };
    finishImport();
    await importing;
    expect(video.target?.shot.shot_id).toBe('shot_002');
    expect(replicate.shots.map(item => item.source_asset_id)).toEqual(['', '']);
    expect(assets.assets.some(asset => asset.path === output)).toBe(true);
    expect(useAppStore().toasts.at(-1)?.message).toContain('生成目标已变化');
  });
});
