import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { setActivePinia, createPinia } from 'pinia';
import { apiClient } from '../services/api-client';
import {
  useAnalysisStore,
  buildAnalysisStatusView,
  buildConfirmPayload,
  mergeAdoptShots,
  paginateItems,
  summarizeBlocked,
  isTerminalAnalysisState,
  isActiveAnalysisState,
  ANALYSIS_SHOT_PAGE_SIZE,
} from '../stores/analysis-store';
import { useReplicateStore } from '../stores/replicate-store';
import { useAppStore } from '../stores/app-state';
import {
  confirmationReasonLabel,
  confidencePercent,
  formatSeconds,
  resolveSignedUrl,
} from '../types/analysis';
import { ANALYSIS_SCHEMA } from '../types/analysis';
import type {
  AdoptPlan,
  AnalysisMeta,
  AnalysisResult,
  AnalysisShot,
  AnalysisState,
} from '../types/analysis';

/**
 * 参考片深度拆解：状态机 / 五态展示 / 确认 / 采用 / 分页。
 *
 * 这里的断言都对着"用户会看到什么、请求会发出什么"，
 * 不测实现细节（改内部结构不该让这些用例变红）。
 */

function makeShot(overrides: Partial<AnalysisShot> = {}): AnalysisShot {
  return {
    shot_id: 'shot_001',
    index: 1,
    start: 0,
    end: 3,
    duration: 3,
    production: {
      label: 'ai_video',
      label_zh: 'AI 生成视频',
      group: 'generate',
      confidence: 0.82,
      decided_by: 'deterministic',
      evidence: ['纹理呈照片特征', '首末帧差异大'],
    },
    visual: {
      framing: { shot_size: '中景' },
      camera: { support_zh: '移动机位' },
      motion: { temporal_family: 'dynamic', zoom_per_s: 0.02 },
    },
    overlay: {
      layers: [{ kind: 'caption', kind_zh: '字幕', texts: ['春季上新'] }],
      kinds: ['caption'],
    },
    material: {
      items: [
        { kind: 'product', kind_zh: '产品图', real_material: true, description: '口红特写' },
        { kind: 'sticker', kind_zh: '贴纸', real_material: false },
      ],
    },
    preview: {
      first: 'shots/shot_001_first.jpg',
      urls: { first: '/api/v1/analyses/ana_1/shots/shot_001/preview?kind=first&exp=1&sig=x' },
    },
    needs_confirmation: true,
    confirmation_reasons: ['confidence_below_threshold', 'no_visual_model'],
    ...overrides,
  };
}

function makeResult(overrides: Partial<AnalysisResult> = {}): AnalysisResult {
  return {
    schema: ANALYSIS_SCHEMA,
    analysis_id: 'ana_1',
    reference_asset_id: 'ref',
    state: 'partial',
    source: { filename: '参考片.mp4', duration: 7.5 },
    shots: [makeShot(), makeShot({ shot_id: 'shot_002', index: 2, start: 3, end: 7.5, duration: 4.5 })],
    confirmation: { pending_shots: 2, total_shots: 2, threshold: 0.65, confirmed: false },
    degradations: [
      { code: 'VLM_NOT_CONFIGURED', message: '未配置视觉模型：制作方式只由像素与元数据统计判断' },
      { code: 'OCR_DISABLED', message: '本次未启用 OCR：字幕/花字的时间轴缺失' },
    ],
    ...overrides,
  };
}

function makeMeta(overrides: Partial<AnalysisMeta> = {}): AnalysisMeta {
  return {
    analysis_id: 'ana_1',
    reference_asset_id: 'ref',
    state: 'partial',
    stage: 'done',
    progress: 100,
    message: '分析完成，但有降级或待确认项',
    ...overrides,
  };
}

beforeEach(() => {
  setActivePinia(createPinia());
  apiClient.setMockEnabled(false);
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
});

// ---------------------------------------------------------------------------
// 纯逻辑：展示与校验
// ---------------------------------------------------------------------------
describe('深度拆解五态展示', () => {
  it('partial 不等同于成功：标题说明有降级，并把降级说明逐条列出', () => {
    const view = buildAnalysisStatusView(makeMeta(), makeResult());
    expect(view).not.toBeNull();
    expect(view!.kind).toBe('partial');
    expect(view!.title).toBe('分析完成，但有降级');
    expect(view!.degradations).toEqual([
      '未配置视觉模型：制作方式只由像素与元数据统计判断',
      '本次未启用 OCR：字幕/花字的时间轴缺失',
    ]);
  });

  it('succeeded 与 partial 显示不同，且成功时不列降级', () => {
    const view = buildAnalysisStatusView(
      makeMeta({ state: 'succeeded' }),
      makeResult({ state: 'succeeded', degradations: [] }),
    );
    expect(view!.kind).toBe('succeeded');
    expect(view!.title).toBe('分析完成');
    expect(view!.degradations).toEqual([]);
  });

  it('failed 显示 error.code + error.message', () => {
    const view = buildAnalysisStatusView(
      makeMeta({
        state: 'failed',
        stage: 'failed',
        message: '分析器没有产出可解析结果',
        error: { code: 'E_ANALYSIS_INVALID', message: '分析器没有产出可解析结果' },
      }),
      null,
    );
    expect(view!.kind).toBe('failed');
    expect(view!.title).toBe('分析失败');
    expect(view!.errorCode).toBe('E_ANALYSIS_INVALID');
    expect(view!.errorMessage).toBe('分析器没有产出可解析结果');
  });

  it('cancelled 单独一态，不混成失败', () => {
    const view = buildAnalysisStatusView(
      makeMeta({ state: 'cancelled', stage: 'cancelled', message: '分析已取消', error: { code: 'E_CANCELLED', message: '分析已取消' } }),
      null,
    );
    expect(view!.kind).toBe('cancelled');
    expect(view!.title).toBe('已取消');
    expect(view!.errorCode).toBe('E_CANCELLED');
  });

  it('运行中显示阶段与进度，并按 running 渲染', () => {
    const view = buildAnalysisStatusView(
      makeMeta({ state: 'running', stage: 'analyzing', progress: 42, message: '逐镜分析 3/8' }),
      null,
    );
    expect(view!.kind).toBe('running');
    expect(view!.progress).toBe(42);
    expect(view!.stage).toBe('analyzing');
  });

  it('confirmation.pending_shots > 0 时额外标记有待人工确认的镜头（与状态独立）', () => {
    const view = buildAnalysisStatusView(
      makeMeta({ state: 'succeeded' }),
      makeResult({ state: 'succeeded', degradations: [], confirmation: { pending_shots: 3, total_shots: 8 } }),
    );
    expect(view!.kind).toBe('succeeded');
    expect(view!.hasPending).toBe(true);
    expect(view!.pendingCount).toBe(3);
  });

  it('没有任何分析时不出状态块', () => {
    expect(buildAnalysisStatusView(null, null)).toBeNull();
  });

  it('列表接口的摘要（summary，不是 summary_brief）里的待确认数也认', () => {
    const view = buildAnalysisStatusView(
      { analysis_id: 'ana_1', state: 'partial', summary: { shot_count: 9, pending_shots: 5 } },
      null,
    );
    expect(view!.pendingCount).toBe(5);
    expect(view!.hasPending).toBe(true);
  });

  it('终态/运行中的判定与后端 schema 一致', () => {
    expect(isTerminalAnalysisState('succeeded')).toBe(true);
    expect(isTerminalAnalysisState('partial')).toBe(true);
    expect(isTerminalAnalysisState('failed')).toBe(true);
    expect(isTerminalAnalysisState('cancelled')).toBe(true);
    expect(isTerminalAnalysisState('running')).toBe(false);
    expect(isActiveAnalysisState('queued')).toBe(true);
    expect(isActiveAnalysisState('cancelling')).toBe(true);
    expect(isActiveAnalysisState('partial')).toBe(false);
  });
});

describe('确认原因 / 数值格式化', () => {
  it('确认原因码翻成中文，未知码原样保留', () => {
    expect(confirmationReasonLabel('confidence_below_threshold')).toBe('置信度偏低');
    expect(confirmationReasonLabel('upstream_uncertain')).toBe('上游标记不确定');
    expect(confirmationReasonLabel('readers_disagree')).toBe('多种判断不一致');
    expect(confirmationReasonLabel('unknown_label')).toBe('制作方式未识别');
    expect(confirmationReasonLabel('no_visual_model')).toBe('缺少本镜看图证据');
    expect(confirmationReasonLabel('visual_text_incomplete')).toBe('看图结果缺少具体描述');
    expect(confirmationReasonLabel('brand_new_code')).toBe('brand_new_code');
    expect(confirmationReasonLabel('')).toBe('');
  });

  it('时间轴两位小数、置信度百分比、缺失值不编造', () => {
    expect(formatSeconds(3.456)).toBe('3.46');
    expect(formatSeconds(undefined)).toBe('0.00');
    expect(confidencePercent(0.824)).toBe('82%');
    expect(confidencePercent(undefined)).toBe('');
  });
});

describe('预览图地址拼接', () => {
  it('签名相对地址拼 apiBaseUrl，绝对地址原样返回', () => {
    expect(resolveSignedUrl('http://127.0.0.1:8760', '/api/v1/analyses/ana_1/x.jpg')).toBe(
      'http://127.0.0.1:8760/api/v1/analyses/ana_1/x.jpg',
    );
    expect(resolveSignedUrl('http://127.0.0.1:8760/', 'api/v1/x.jpg')).toBe(
      'http://127.0.0.1:8760/api/v1/x.jpg',
    );
    expect(resolveSignedUrl('http://127.0.0.1:8760', 'https://cdn/x.jpg')).toBe('https://cdn/x.jpg');
    expect(resolveSignedUrl('http://127.0.0.1:8760', '')).toBe('');
  });

  it('绝不把本地绝对路径拼进 img 地址', () => {
    expect(resolveSignedUrl('http://x', 'D:\\九日AI剪辑输出\\参考片.jpg')).toBe('');
    expect(resolveSignedUrl('http://x', 'C:/shots/a.jpg')).toBe('');
    expect(resolveSignedUrl('http://x', '\\\\nas\\share\\a.jpg')).toBe('');
  });
});

describe('确认请求体组装', () => {
  const shots = [makeShot(), makeShot({ shot_id: 'shot_002', index: 2, start: 3, end: 7.5 })];

  it('勾选的镜头连区间一起提交（区间默认取分析结果）', () => {
    const built = buildConfirmPayload(shots, ['shot_001'], {}, 7.5);
    expect(built.ok).toBe(true);
    expect(built.payload.confirmed_shot_ids).toEqual(['shot_001']);
    expect(built.payload.adopted_shots).toEqual([
      { shot_id: 'shot_001', reference_start_seconds: 0, reference_end_seconds: 3 },
    ]);
  });

  it('用户改过的区间按改后的值提交（保留三位小数）', () => {
    const built = buildConfirmPayload(shots, ['shot_002'], { shot_002: { start: 3.25, end: 6.5 } }, 7.5);
    expect(built.ok).toBe(true);
    expect(built.payload.adopted_shots[0]).toEqual({
      shot_id: 'shot_002',
      reference_start_seconds: 3.25,
      reference_end_seconds: 6.5,
    });
  });

  it('end <= start 直接拦下，不发请求', () => {
    const built = buildConfirmPayload(shots, ['shot_001'], { shot_001: { start: 3, end: 2 } }, 7.5);
    expect(built.ok).toBe(false);
    expect(built.message).toContain('结束时间必须大于开始时间');
    expect(built.payload.confirmed_shot_ids).toEqual([]);
  });

  it('区间越界、负数、非数字都拦下', () => {
    expect(buildConfirmPayload(shots, ['shot_002'], { shot_002: { start: 3, end: 99 } }, 7.5).ok).toBe(false);
    expect(buildConfirmPayload(shots, ['shot_001'], { shot_001: { start: -1, end: 2 } }, 7.5).ok).toBe(false);
    expect(buildConfirmPayload(shots, ['shot_001'], { shot_001: { start: NaN, end: 2 } }, 7.5).ok).toBe(false);
  });

  it('一个都没勾选时明确说要先勾选', () => {
    const built = buildConfirmPayload(shots, [], {}, 7.5);
    expect(built.ok).toBe(false);
    expect(built.message).toContain('还没勾选');
  });
});

describe('采用计划合并进分镜表', () => {
  it('只写参考区间、绝不替用户选素材；同名镜头已选素材原样保留', () => {
    const existing = [
      {
        shot_id: 'shot_001',
        reference_start_seconds: 0,
        reference_end_seconds: 3,
        source_asset_id: 'src_a',
        source_start_seconds: 1,
        source_end_seconds: 4,
      },
    ];
    const mapping = [
      {
        shot_id: 'shot_001',
        reference_start_seconds: 0.5,
        reference_end_seconds: 2.5,
        source_asset_id: '',
        source_start_seconds: 0,
        source_end_seconds: 2,
      },
      {
        shot_id: 'shot_009',
        reference_start_seconds: 2.5,
        reference_end_seconds: 6,
        source_asset_id: '',
        source_start_seconds: 0,
        source_end_seconds: 3.5,
      },
    ];
    const merged = mergeAdoptShots(existing, mapping);
    expect(merged).toHaveLength(2);
    expect(merged[0].reference_start_seconds).toBe(0.5);
    expect(merged[0].reference_end_seconds).toBe(2.5);
    // 素材是用户的选择，分析不许覆盖或代为指定
    expect(merged[0].source_asset_id).toBe('src_a');
    expect(merged[0].source_start_seconds).toBe(1);
    expect(merged[1].source_asset_id).toBe('');
    expect(merged[1].source_start_seconds).toBe(0);
    expect(merged[1].source_end_seconds).toBe(3.5);
  });

  it('采用计划被拦住的原因拼成一句人话', () => {
    const plan = {
      ready: false,
      blocked: [
        { shot_id: 'shot_001', reason: 'unconfirmed', message: '这一镜还没确认，不能带进出片流程' },
        { shot_id: 'shot_002', reason: 'range_invalid', message: '镜头区间非法' },
        { shot_id: 'shot_003', reason: 'unconfirmed', message: '这一镜还没确认，不能带进出片流程' },
        { shot_id: 'shot_004', reason: 'unconfirmed', message: '这一镜还没确认，不能带进出片流程' },
      ],
    } as AdoptPlan;
    const text = summarizeBlocked(plan);
    expect(text).toContain('shot_001：这一镜还没确认');
    expect(text).toContain('还有 1 个镜头未就绪');
    expect(summarizeBlocked({ ready: true, blocked: [] } as AdoptPlan)).toBe('');
  });
});

describe('长列表分页', () => {
  const list = Array.from({ length: 130 }, (_, i) => ({ id: i }));

  it(`最多 ${ANALYSIS_SHOT_PAGE_SIZE} 镜一页，超出分页`, () => {
    const first = paginateItems(list, 1);
    expect(first.items).toHaveLength(ANALYSIS_SHOT_PAGE_SIZE);
    expect(first.totalPages).toBe(3);
    expect(first.total).toBe(130);
    const last = paginateItems(list, 3);
    expect(last.items).toHaveLength(10);
  });

  it('60 镜以内不分页；页码越界自动夹住', () => {
    expect(paginateItems(list.slice(0, 60), 1).totalPages).toBe(1);
    expect(paginateItems(list, 99).page).toBe(3);
    expect(paginateItems(list, 0).page).toBe(1);
  });
});

// ---------------------------------------------------------------------------
// Store：能力门禁 / 请求体 / 轮询 / 确认 / 采用
// ---------------------------------------------------------------------------
describe('深度拆解 store', () => {
  function readyCapability() {
    return {
      available: true,
      ready: true,
      python: '3.12.10',
      source: 'bundled',
      models_prepared: false,
      missing_modules: [],
      optional_missing: ['rapidocr_onnxruntime'],
      ffmpeg: 'system',
      ffmpeg_write_ok: true,
      version: '0.1.0',
      reason: '人脸模型未预置：首次分析会联网下载（约 232 KB）',
      modes: { offline: { available: true }, vlm: { available: false } },
    };
  }

  it('能力不可用时锁定入口，并保留后端 reason 原文', async () => {
    const spy = vi.spyOn(apiClient, 'requestLegacy').mockResolvedValue({
      available: false,
      ready: false,
      missing_modules: ['cv2'],
      reason: '缺少依赖模块：cv2',
    } as never);
    const replicate = useReplicateStore();
    replicate.referenceAssetId = 'ref';
    const store = useAnalysisStore();

    await store.loadCapability(true);

    expect(spy).toHaveBeenCalledTimes(1);
    expect(store.capabilityUsable).toBe(false);
    expect(store.canStart).toBe(false);
    expect(store.capabilityBlockReason).toBe('缺少依赖模块：cv2');
  });

  it('ffmpeg_write_ok=false 是真实故障：整块禁用，原因原文透出', async () => {
    vi.spyOn(apiClient, 'requestLegacy').mockResolvedValue({
      available: true,
      ready: true,
      models_prepared: true,
      ffmpeg: 'bundled',
      ffmpeg_write_ok: false,
      reason: 'ffmpeg 无法写入工作目录',
    } as never);
    const replicate = useReplicateStore();
    replicate.referenceAssetId = 'ref';
    const store = useAnalysisStore();

    await store.loadCapability(true);

    expect(store.capabilityUsable).toBe(false);
    expect(store.canStart).toBe(false);
    expect(store.capabilityBlockReason).toBe('ffmpeg 无法写入工作目录');
  });

  it('ready=false 只挡视觉模型，离线分析仍然可以开始', async () => {
    vi.spyOn(apiClient, 'requestLegacy').mockResolvedValue({
      available: true,
      ready: false,
      models_prepared: false,
      ffmpeg_write_ok: true,
      reason: '视觉模型未配置：本次只能做离线分析',
    } as never);
    const replicate = useReplicateStore();
    replicate.referenceAssetId = 'ref';
    const store = useAnalysisStore();

    await store.loadCapability(true);

    expect(store.capabilityUsable).toBe(true);
    expect(store.canStart).toBe(true);
    expect(store.canUseVlm).toBe(false);
  });

  it('能力探测走缓存：短时间内重复调用不再起探测', async () => {
    const spy = vi.spyOn(apiClient, 'requestLegacy').mockResolvedValue(readyCapability() as never);
    const store = useAnalysisStore();
    await store.loadCapability();
    await store.loadCapability();
    expect(spy).toHaveBeenCalledTimes(1);
    await store.loadCapability(true);
    expect(spy).toHaveBeenCalledTimes(2);
  });

  it('视觉模型按服务端能力放行，本地人脸模型缺失仍可看图；离线开关优先', async () => {
    const spy = vi.spyOn(apiClient, 'requestLegacy');
    spy.mockResolvedValue(readyCapability() as never);
    const store = useAnalysisStore();
    await store.loadCapability(true);
    expect(store.canUseVlm).toBe(false);

    spy.mockResolvedValue({ ...readyCapability(), vlm_configured: true,
      modes: { vlm: { available: true } } } as never);
    await store.loadCapability(true);
    expect(store.canUseVlm).toBe(true);

    store.enableVlm = true;
    expect(store.offlineOnly).toBe(true);
    expect(store.effectiveVlm).toBe(false);
    store.offlineOnly = false;
    expect(store.effectiveVlm).toBe(true);
    store.offlineOnly = true;
    expect(store.effectiveVlm).toBe(false);
  });

  it('人脸模型齐全但未配置视觉服务时保持视觉开关禁用', () => {
    const store = useAnalysisStore();
    store.capability = { ...readyCapability(), models_prepared: true, vlm_configured: false } as never;
    expect(store.canUseVlm).toBe(false);
  });

  it('创建分析：默认离线（mode.vlm=false），「只用离线分析」带 offline_only=true', async () => {
    const bodies: any[] = [];
    vi.spyOn(apiClient, 'requestLegacy').mockImplementation(async (path: string, init?: any) => {
      if (path === '/analyses') {
        bodies.push(JSON.parse(String(init?.body || '{}')));
        return { analysis: makeMeta({ state: 'queued', stage: 'queued', progress: 0 }) } as never;
      }
      if (path.startsWith('/analyses?')) return { analyses: [] } as never;
      if (path === '/analyses/ana_1') return { analysis: makeMeta({ state: 'queued' }) } as never;
      return {} as never;
    });
    const replicate = useReplicateStore();
    replicate.referenceAssetId = 'ref';
    const store = useAnalysisStore();
    store.capability = { available: true, ready: true, models_prepared: true, ffmpeg_write_ok: true } as never;

    store.enableVlm = true;
    store.offlineOnly = true;
    expect(await store.startAnalysis()).toBe(true);

    expect(bodies).toHaveLength(1);
    expect(bodies[0].reference_asset_id).toBe('ref');
    expect(bodies[0].mode).toEqual({ vlm: false });
    expect(bodies[0].offline_only).toBe(true);
    expect(bodies[0].client_request_id).toMatch(/^ana_/);
    expect(store.isPolling).toBe(true);
    store.stopPolling();
  });

  it('视觉分析先确认本次费用，提交后与参考片变化后重置', async () => {
    const bodies: any[] = [];
    vi.spyOn(apiClient, 'requestLegacy').mockImplementation(async (path: string, init?: any) => {
      if (path === '/analyses') {
        bodies.push(JSON.parse(init.body));
        return { analysis: makeMeta({ state: 'queued' }) } as never;
      }
      return { analyses: [] } as never;
    });
    const replicate = useReplicateStore();
    replicate.referenceAssetId = 'ref';
    const store = useAnalysisStore();
    store.capability = readyCapability() as never;
    store.offlineOnly = false;
    store.enableVlm = true;
    expect(await store.startAnalysis()).toBe(false);
    expect(bodies).toHaveLength(0);
    store.visualFeeConfirmed = true;
    expect(await store.startAnalysis()).toBe(true);
    expect(bodies[0]).toMatchObject({ mode: {vlm: true}, offline_only: false, visual_fee_confirmed: true });
    expect(store.visualFeeConfirmed).toBe(false);
    store.stopPolling();
    store.visualFeeConfirmed = true;
    replicate.referenceAssetId = 'other';
    expect(store.visualFeeConfirmed).toBe(false);
  });

  it('轮询每 2 秒一次，到终态自动停并拉结果', async () => {
    vi.useFakeTimers();
    const states: AnalysisState[] = ['running', 'running', 'succeeded'];
    let pollIndex = 0;
    let snapshotCalls = 0;
    let resultCalls = 0;
    vi.spyOn(apiClient, 'requestLegacy').mockImplementation(async (path: string) => {
      if (path === '/analyses') return { analysis: makeMeta({ state: 'queued' }) } as never;
      if (path.startsWith('/analyses?')) return { analyses: [] } as never;
      if (path === '/analyses/ana_1/result') {
        resultCalls += 1;
        return makeResult({ state: 'succeeded', degradations: [] }) as never;
      }
      if (path === '/analyses/ana_1') {
        snapshotCalls += 1;
        const state = states[Math.min(pollIndex, states.length - 1)];
        pollIndex += 1;
        return { analysis: makeMeta({ state, stage: state === 'succeeded' ? 'done' : 'analyzing' }) } as never;
      }
      return {} as never;
    });
    const replicate = useReplicateStore();
    replicate.referenceAssetId = 'ref';
    const store = useAnalysisStore();
    store.capability = { available: true, ready: true, models_prepared: false, ffmpeg_write_ok: true } as never;

    await store.startAnalysis();
    expect(store.isPolling).toBe(true);
    expect(snapshotCalls).toBe(0);

    await vi.advanceTimersByTimeAsync(2000);
    expect(snapshotCalls).toBe(1);
    await vi.advanceTimersByTimeAsync(2000);
    expect(snapshotCalls).toBe(2);
    await vi.advanceTimersByTimeAsync(2000);
    expect(snapshotCalls).toBe(3);
    expect(store.isPolling).toBe(false);
    expect(resultCalls).toBe(1);
    expect(store.currentResult?.shots).toHaveLength(2);

    // 终态之后不再有请求
    await vi.advanceTimersByTimeAsync(6000);
    expect(snapshotCalls).toBe(3);
  });

  it('stopPolling（组件卸载）之后不再发查询', async () => {
    vi.useFakeTimers();
    let snapshotCalls = 0;
    vi.spyOn(apiClient, 'requestLegacy').mockImplementation(async (path: string) => {
      if (path === '/analyses') return { analysis: makeMeta({ state: 'queued' }) } as never;
      if (path.startsWith('/analyses?')) return { analyses: [] } as never;
      if (path === '/analyses/ana_1') {
        snapshotCalls += 1;
        return { analysis: makeMeta({ state: 'running' }) } as never;
      }
      return {} as never;
    });
    const replicate = useReplicateStore();
    replicate.referenceAssetId = 'ref';
    const store = useAnalysisStore();
    store.capability = { available: true, ready: true, ffmpeg_write_ok: true } as never;

    await store.startAnalysis();
    await vi.advanceTimersByTimeAsync(2000);
    const callsAfterFirstTick = snapshotCalls;
    store.stopPolling();
    await vi.advanceTimersByTimeAsync(6000);
    expect(snapshotCalls).toBe(callsAfterFirstTick);
    expect(store.isPolling).toBe(false);
  });

  it('失败/取消没有结果文件：清空结果但保留五态展示', async () => {
    vi.spyOn(apiClient, 'requestLegacy').mockImplementation(async (path: string) => {
      if (path === '/analyses/ana_1') {
        return { analysis: makeMeta({ state: 'failed', error: { code: 'E_TIMEOUT', message: '分析超时（1800 秒）' } }) } as never;
      }
      if (path === '/analyses/ana_1/result') throw new Error('分析结果不存在或未完成');
      if (path.startsWith('/analyses?')) return { analyses: [] } as never;
      return {} as never;
    });
    const store = useAnalysisStore();
    await store.selectAnalysis('ana_1');
    expect(store.currentResult).toBeNull();
    expect(store.statusView?.kind).toBe('failed');
    expect(store.statusView?.errorCode).toBe('E_TIMEOUT');
  });

  it('确认：提交 confirmed_shot_ids + adopted_shots，区间非法时不发请求', async () => {
    const posts: any[] = [];
    vi.spyOn(apiClient, 'requestLegacy').mockImplementation(async (path: string, init?: any) => {
      if (path === '/analyses/ana_1/confirm') {
        posts.push(JSON.parse(String(init?.body || '{}')));
        return {} as never;
      }
      if (path === '/analyses/ana_1/result') return makeResult() as never;
      if (path.startsWith('/analyses?')) return { analyses: [] } as never;
      return {} as never;
    });
    const store = useAnalysisStore();
    store.currentMeta = makeMeta();
    store.currentResult = makeResult();

    // 先把区间改坏：不发请求
    store.toggleShotSelection('shot_001');
    store.setShotRange('shot_001', { start: 2, end: 1 });
    expect(await store.confirmShots()).toBe(false);
    expect(posts).toHaveLength(0);

    store.setShotRange('shot_001', { start: 0.5, end: 2.5 });
    expect(await store.confirmShots()).toBe(true);
    expect(posts).toHaveLength(1);
    expect(posts[0].confirmed_shot_ids).toEqual(['shot_001']);
    expect(posts[0].adopted_shots[0]).toEqual({
      shot_id: 'shot_001',
      reference_start_seconds: 0.5,
      reference_end_seconds: 2.5,
    });
  });

  it('采用：ready=false 时一个字都不写，并把 blocked 原因告诉用户', async () => {
    vi.spyOn(apiClient, 'requestLegacy').mockImplementation(async (path: string) => {
      if (path === '/analyses/ana_1/adopt-plan') {
        return {
          analysis_id: 'ana_1',
          reference_asset_id: 'ref',
          ready: false,
          ready_count: 0,
          blocked: [{ shot_id: 'shot_001', reason: 'unconfirmed', message: '这一镜还没确认，不能带进出片流程' }],
          shots: [],
          shot_mapping: [],
        } as never;
      }
      return {} as never;
    });
    const replicate = useReplicateStore();
    replicate.referenceAssetId = 'ref';
    const before = replicate.shots.map((shot) => ({ ...shot }));
    const store = useAnalysisStore();
    store.currentMeta = makeMeta();

    expect(await store.adoptToReplicate()).toBe(false);
    expect(replicate.shots).toEqual(before);
    const app = useAppStore();
    const toast = app.toasts[app.toasts.length - 1];
    expect(toast.type).toBe('warning');
    expect(toast.message || '').toContain('这一镜还没确认');
  });

  it('确认保存和结果刷新期间等待采用', async () => {
    const request = vi.spyOn(apiClient, 'requestLegacy');
    const store = useAnalysisStore();
    store.confirming = true;
    expect(await store.adoptToReplicate()).toBe(false);
    store.confirming = false;
    store.resultLoading = true;
    expect(await store.adoptToReplicate()).toBe(false);
    expect(request).not.toHaveBeenCalled();
  });

  it('采用：ready=true 时批量写入 shots，素材留空；可以撤回上次采用', async () => {
    vi.spyOn(apiClient, 'requestLegacy').mockImplementation(async (path: string) => {
      if (path === '/analyses/ana_1/adopt-plan') {
        return {
          analysis_id: 'ana_1',
          reference_asset_id: 'ref',
          ready: true,
          ready_count: 2,
          blocked: [],
          shots: [],
          shot_mapping: [
            { shot_id: 'shot_001', reference_start_seconds: 0, reference_end_seconds: 1.8, source_asset_id: '', source_start_seconds: 0, source_end_seconds: 1.8 },
            { shot_id: 'shot_002', reference_start_seconds: 1.8, reference_end_seconds: 4.25, source_asset_id: '', source_start_seconds: 0, source_end_seconds: 2.45 },
          ],
        } as never;
      }
      return {} as never;
    });
    const replicate = useReplicateStore();
    replicate.referenceAssetId = 'ref';
    const before = replicate.shots.map((shot) => ({ ...shot }));
    const store = useAnalysisStore();
    store.currentMeta = makeMeta();

    expect(await store.adoptToReplicate()).toBe(true);
    expect(replicate.shots).toHaveLength(2);
    expect(replicate.shots.map((shot) => [shot.reference_start_seconds, shot.reference_end_seconds]))
      .toEqual([[0, 1.8], [1.8, 4.25]]);
    // 素材必须用户自己选
    expect(replicate.shots.every((shot) => shot.source_asset_id === '')).toBe(true);
    expect(store.canUndoAdopt).toBe(true);

    expect(store.undoAdopt()).toBe(true);
    expect(replicate.shots).toEqual(before);
    expect(store.canUndoAdopt).toBe(false);
  });

  it('采用：分析属于另一条参考视频时拒绝写入', async () => {
    vi.spyOn(apiClient, 'requestLegacy').mockImplementation(async (path: string) => {
      if (path === '/analyses/ana_1/adopt-plan') {
        return {
          analysis_id: 'ana_1',
          reference_asset_id: 'another-ref',
          ready: true,
          blocked: [],
          shot_mapping: [
            { shot_id: 'shot_001', reference_start_seconds: 0, reference_end_seconds: 2, source_asset_id: '', source_start_seconds: 0, source_end_seconds: 2 },
          ],
        } as never;
      }
      return {} as never;
    });
    const replicate = useReplicateStore();
    replicate.referenceAssetId = 'ref';
    const before = replicate.shots.map((shot) => ({ ...shot }));
    const store = useAnalysisStore();
    store.currentMeta = makeMeta();

    expect(await store.adoptToReplicate()).toBe(false);
    expect(replicate.shots).toEqual(before);
  });

  it('所有未被用户确认的镜头均可筛选和全选，包括高置信度镜头', () => {
    const store = useAnalysisStore();
    store.currentResult = makeResult({
      shots: [
        makeShot({ shot_id: 'shot_001', needs_confirmation: true }),
        makeShot({ shot_id: 'shot_002', index: 2, needs_confirmation: false }),
        makeShot({ shot_id: 'shot_003', index: 3, needs_confirmation: true }),
      ],
    });
    expect(store.shots).toHaveLength(3);
    store.pendingOnly = true;
    expect(store.visibleShots.map((shot) => shot.shot_id)).toEqual(['shot_001', 'shot_002', 'shot_003']);

    store.selectAllPending();
    expect(store.selectedShotIds).toEqual(['shot_001', 'shot_002', 'shot_003']);
    expect(store.selectedCount).toBe(3);

    store.toggleShotSelection('shot_001', false);
    expect(store.selectedShotIds).toEqual(['shot_002', 'shot_003']);
  });

  it('切换参考视频时清掉上一条片子的结果', async () => {
    vi.spyOn(apiClient, 'requestLegacy').mockImplementation(async (path: string) => {
      if (path.startsWith('/analyses?')) return { analyses: [] } as never;
      return {} as never;
    });
    const replicate = useReplicateStore();
    replicate.referenceAssetId = 'ref';
    const store = useAnalysisStore();
    store.currentMeta = makeMeta({ reference_asset_id: 'ref' });
    store.currentResult = makeResult();

    replicate.referenceAssetId = 'ref2';
    await store.syncForAsset();
    expect(store.currentMeta).toBeNull();
    expect(store.currentResult).toBeNull();
  });

  it('刷新后恢复已完成分析的字幕时间轴', async () => {
    const meta = makeMeta({ state: 'partial', reference_asset_id: 'ref' });
    const result = makeResult();
    result.packaging = { text_cues: [{ start: 2, end: 4, kind: 'subtitle', text: '让孩子爱上阅读' }] };
    vi.spyOn(apiClient, 'requestLegacy').mockImplementation(async (path: string) => {
      if (path.startsWith('/analyses?')) return { analyses: [meta] } as never;
      if (path.endsWith('/result')) return result as never;
      if (path.endsWith('/confirmation')) return { confirmation: {} } as never;
      return { analysis: meta } as never;
    });
    useReplicateStore().referenceAssetId = 'ref';
    const store = useAnalysisStore();
    await store.syncForAsset();
    expect(store.currentMeta?.analysis_id).toBe(meta.analysis_id);
    expect(store.currentResult?.packaging?.text_cues).toEqual(result.packaging.text_cues);
    expect(store.isPolling).toBe(false);
  });

  it('切走再回来（Quick→Hypit→Quick）要重新接上轮询', async () => {
    // 面板 unmount 时 stopPolling，但 store 是单例、currentMeta 留着。
    // 回来时不重启轮询的话，后端跑完了前端也不刷新，进度永远停在切走那一刻。
    const active = makeMeta({ state: 'running' });
    vi.spyOn(apiClient, 'requestLegacy').mockImplementation(async (path: string) => {
      if (path.startsWith('/analyses?')) return { analyses: [active] } as never;
      return {} as never;
    });
    const replicate = useReplicateStore();
    replicate.referenceAssetId = 'ref';
    const store = useAnalysisStore();
    store.currentMeta = active; // 上一次进来时留下的
    store.stopPolling();        // 面板被卸载时做的事
    expect(store.isPolling).toBe(false);

    await store.syncForAsset();
    expect(store.isPolling).toBe(true);
  });

  it('重新打开已确认的分析：用保存的采用区间覆盖检测器区间', async () => {
    // /result 里的 shot.start/end 永远是检测器原始值；用户改过的区间存在
    // confirmation.adopted_shots 里，采用到分镜表用的也是那份 override。
    // 不灌回去的话，界面显示的和实际采用的不是一套，再确认一次就把用户的编辑覆盖了。
    localStorage.clear();
    vi.spyOn(apiClient, 'requestLegacy').mockImplementation(async (path: string) => {
      if (path === '/analyses/ana_1/result') return makeResult() as never;
      if (path === '/analyses/ana_1/confirmation') {
        return {
          confirmation: {
            adopted_shots: [
              { shot_id: 'shot_001', reference_start_seconds: 0.5, reference_end_seconds: 2.5 },
            ],
          },
        } as never;
      }
      if (path.startsWith('/analyses?')) return { analyses: [] } as never;
      return {} as never;
    });
    const store = useAnalysisStore();
    store.currentMeta = makeMeta();

    await store.selectAnalysis('ana_1');

    expect(store.shotRanges['shot_001']).toEqual({ start: 0.5, end: 2.5 });
  });

  it('切换参考复刻分析记录后恢复各自的镜头勾选和区间', async () => {
    localStorage.clear();
    vi.spyOn(apiClient, 'requestLegacy').mockImplementation(async (path: string) => {
      if (path.startsWith('/analyses/ana') && path.endsWith('/result')) {
        return makeResult({ analysis_id: path.includes('ana_1') ? 'ana_1' : 'ana_2' }) as never;
      }
      if (path.startsWith('/analyses/ana') && path.endsWith('/confirmation')) return { confirmation: {} } as never;
      if (path === '/analyses/ana_1') return { analysis: makeMeta({ analysis_id: 'ana_1', reference_asset_id: 'ref' }) } as never;
      if (path === '/analyses/ana_2') return { analysis: makeMeta({ analysis_id: 'ana_2', reference_asset_id: 'ref' }) } as never;
      return {} as never;
    });
    const store = useAnalysisStore();
    store.history = [makeMeta({ analysis_id: 'ana_1', reference_asset_id: 'ref' }),
      makeMeta({ analysis_id: 'ana_2', reference_asset_id: 'ref' })];
    store.currentMeta = store.history[0];
    store.currentResult = makeResult();
    store.selectedShotIds = ['shot_002'];
    store.shotRanges = { shot_001: { start: 0.25, end: 2.75 } };
    await store.selectAnalysis('ana_2');
    store.selectedShotIds = ['shot_001'];
    store.shotRanges = { shot_002: { start: 3.2, end: 6.8 } };
    await store.selectAnalysis('ana_1');
    expect(store.selectedShotIds).toEqual(['shot_002']);
    expect(store.shotRanges).toMatchObject({ shot_001: { start: 0.25, end: 2.75 } });
    await store.selectAnalysis('ana_2');
    expect(store.selectedShotIds).toEqual(['shot_001']);
    expect(store.shotRanges).toMatchObject({ shot_002: { start: 3.2, end: 6.8 } });
  });


  it('自动拆镜头还没回来时，采用被拦下且不写分镜表', async () => {
    // 拆分结果回来会整表覆盖 shots，采用完再被覆盖，用户会以为「采用没生效」。
    const replicate = useReplicateStore();
    replicate.isDetectingShots = true;
    const before = replicate.shots.map((shot) => ({ ...shot }));
    const store = useAnalysisStore();
    store.currentMeta = makeMeta();

    expect(await store.adoptToReplicate()).toBe(false);
    expect(replicate.shots).toEqual(before);
  });

  it('已确认的镜头不再算「待确认」，即使分析器的 needs_confirmation 还挂着', () => {
    // needs_confirmation 是分析器盖的章，确认之后后端不抹它，单独的
    // confirmed_shot_ids 才是「已经确认过」的事实来源。
    const store = useAnalysisStore();
    store.currentResult = makeResult({
      shots: [
        makeShot({ shot_id: 'shot_001', needs_confirmation: true }),
        makeShot({ shot_id: 'shot_002', index: 2, needs_confirmation: true }),
      ],
      confirmation: { confirmed_shot_ids: ['shot_001'], pending_shots: 1, total_shots: 2 },
    });

    expect(store.pendingShots.map((shot) => shot.shot_id)).toEqual(['shot_002']);
    expect(store.confirmedShotIds.has('shot_001')).toBe(true);
  });

  it('连点两条历史分析：先点的那条晚到时不许覆盖后点的', async () => {
    // 历史列表允许连着点，元数据响应会乱序回来。没有选择代号的话，先点的 A 后到
    // 会把已经选好的 B 盖回去，界面显示 A、实际按 B 加载，两边对不上。
    // 用对象持有放行函数：直接 let 一个 null 变量，TS 控制流会把它窄化成 null
    const gate: { release: () => void } = { release: () => {} };
    vi.spyOn(apiClient, 'requestLegacy').mockImplementation(async (path: string) => {
      if (path === '/analyses/anaA') {
        await new Promise<void>((resolve) => { gate.release = resolve; });
        return { analysis: makeMeta({ analysis_id: 'anaA', state: 'succeeded' }) } as never;
      }
      if (path === '/analyses/anaB') {
        return { analysis: makeMeta({ analysis_id: 'anaB', state: 'partial' }) } as never;
      }
      if (path === '/analyses/anaB/confirmation') return { confirmation: {} } as never;
      if (path === '/analyses/anaB/result') {
        return makeResult({ analysis_id: 'anaB' }) as never;
      }
      return {} as never;
    });
    const store = useAnalysisStore();

    const slow = store.selectAnalysis('anaA');
    await store.selectAnalysis('anaB');
    gate.release();
    await slow;

    expect(store.currentMeta?.analysis_id).toBe('anaB');
  });
});
