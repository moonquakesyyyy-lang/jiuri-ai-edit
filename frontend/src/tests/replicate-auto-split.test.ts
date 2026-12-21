import { describe, it, expect, beforeEach, vi } from 'vitest';
import { setActivePinia, createPinia } from 'pinia';
import { useReplicateStore } from '../stores/replicate-store';
import { useAssetStore } from '../stores/asset-store';
import { apiClient } from '../services/api-client';

// 第 5 轮验收：分镜表写死 2 镜（0–7.5s），30 秒参考片只复刻出 7.5 秒。
function seedAssets() {
  const assetStore = useAssetStore() as any;
  const ref = { id: 'ref', asset_id: 'ref', name: 'ref.mp4', path: 'C:/ref.mp4', duration: 30.4, duration_seconds: 30.4, width: 720, height: 1280, fps: 30, size_bytes: 1 };
  const src = { id: 'src', asset_id: 'src', name: 'src.mp4', path: 'C:/src.mp4', duration: 5, duration_seconds: 5, width: 720, height: 1280, fps: 30, size_bytes: 1 };
  assetStore.assets = [ref, src];
  return { ref, src };
}

const sceneResult = {
  asset_id: 'ref', method: 'scene' as const, note: '', duration: 30.4, cut_count: 3,
  shots: [{ start: 0, end: 1.93 }, { start: 1.93, end: 3.57 }, { start: 3.57, end: 30.4 }],
};

describe('爆款复刻自动拆分镜头', () => {
  beforeEach(() => {
    localStorage.clear();
    setActivePinia(createPinia());
    apiClient.setMockEnabled(false);
    vi.restoreAllMocks();
  });

  it('选参考视频后自动按检测结果重建分镜表，覆盖整条参考视频', async () => {
    seedAssets();
    const spy = vi.spyOn(apiClient, 'detectShots').mockResolvedValue(sceneResult);
    const store = useReplicateStore();
    store.setReferenceAsset('ref');
    await vi.waitFor(() => expect(store.isDetectingShots).toBe(false));
    expect(spy).toHaveBeenCalledWith('ref');
    expect(store.shots.map((s) => [s.reference_start_seconds, s.reference_end_seconds]))
      .toEqual([[0, 1.93], [1.93, 3.57], [3.57, 30.4]]);
    expect(store.shots.map((s) => s.shot_id)).toEqual(['shot_001', 'shot_002', 'shot_003']);
    expect(store.shotDetectNote).toContain('3 个镜头');
  });

  it('分镜已经选了素材时，换参考视频不自动覆盖', async () => {
    seedAssets();
    const spy = vi.spyOn(apiClient, 'detectShots').mockResolvedValue(sceneResult);
    const store = useReplicateStore();
    store.shots[0].source_asset_id = 'src';
    store.setReferenceAsset('ref');
    expect(spy).not.toHaveBeenCalled();
    expect(store.shots).toHaveLength(2);
  });

  it('删掉中间镜头后新增，镜头编号保持唯一并接续最后区间', () => {
    const store = useReplicateStore();
    store.addShot();
    store.removeShot('shot_002');
    store.addShot();
    expect(store.shots.map(shot => shot.shot_id)).toEqual(['shot_001', 'shot_003', 'shot_004']);
    expect(store.shots[2].reference_start_seconds).toBe(store.shots[1].reference_end_seconds);
  });

  it('手动重拆时沿用之前统一选的素材', async () => {
    seedAssets();
    vi.spyOn(apiClient, 'detectShots').mockResolvedValue(sceneResult);
    const store = useReplicateStore();
    store.referenceAssetId = 'ref';
    store.applySourceToAll('src');
    await store.autoSplitShots();
    expect(store.shots.every((s) => s.source_asset_id === 'src')).toBe(true);
  });

  it('重拆可撤销，恢复此前逐镜素材与区间', async () => {
    seedAssets();
    vi.spyOn(apiClient, 'detectShots').mockResolvedValue(sceneResult);
    const store = useReplicateStore();
    store.referenceAssetId = 'ref';
    store.shots = [{
      shot_id: 'custom', reference_start_seconds: 1, reference_end_seconds: 4,
      source_asset_id: 'src', source_start_seconds: 0.5, source_end_seconds: 3.5,
    }];
    expect(await store.autoSplitShots()).toBe(true);
    expect(store.canUndoSplit).toBe(true);
    expect(store.undoAutoSplit()).toBe(true);
    expect(store.shots).toEqual([{
      shot_id: 'custom', reference_start_seconds: 1, reference_end_seconds: 4,
      source_asset_id: 'src', source_start_seconds: 0.5, source_end_seconds: 3.5,
    }]);
  });

  it('推荐素材按时长与画幅排序，且每镜不复用同一候选', () => {
    const { ref } = seedAssets();
    const assetStore = useAssetStore() as any;
    const tall = { id: 'tall', asset_id: 'tall', name: 'tall.mp4', duration: 8, duration_seconds: 8, width: 720, height: 1280 };
    const wide = { id: 'wide', asset_id: 'wide', name: 'wide.mp4', duration: 8, duration_seconds: 8, width: 1280, height: 720 };
    assetStore.assets.push(tall, wide);
    const store = useReplicateStore();
    store.referenceAssetId = ref.id;
    store.shots = [
      { shot_id: 'one', reference_start_seconds: 0, reference_end_seconds: 3, source_asset_id: '', source_start_seconds: 0, source_end_seconds: 3 },
      { shot_id: 'two', reference_start_seconds: 3, reference_end_seconds: 6, source_asset_id: '', source_start_seconds: 0, source_end_seconds: 3 },
    ];
    store.shots[0].reference_end_seconds = 6;
    store.shots[1].reference_end_seconds = 9;
    expect(store.candidateAssetsForShot(store.shots[0])[0].id).toBe('tall');
    expect(store.recommendSourcesForUnmappedShots()).toBe(2);
    expect(store.shots.map((shot) => shot.source_asset_id)).toEqual(['tall', 'wide']);
  });

  it('「所有分镜都用」按顺序取素材，不够从头取，和素材一样长的镜头整条用上', () => {
    seedAssets();
    const store = useReplicateStore();
    store.shots = [
      { shot_id: 'a', reference_start_seconds: 0, reference_end_seconds: 2, source_asset_id: '', source_start_seconds: 0, source_end_seconds: 0 },
      { shot_id: 'b', reference_start_seconds: 2, reference_end_seconds: 4, source_asset_id: '', source_start_seconds: 0, source_end_seconds: 0 },
      { shot_id: 'c', reference_start_seconds: 4, reference_end_seconds: 6, source_asset_id: '', source_start_seconds: 0, source_end_seconds: 0 },
      { shot_id: 'd', reference_start_seconds: 6, reference_end_seconds: 11, source_asset_id: '', source_start_seconds: 0, source_end_seconds: 0 },
    ];
    store.applySourceToAll('src');
    expect(store.shots.map((s) => [s.source_start_seconds, s.source_end_seconds]))
      .toEqual([[0, 2], [2, 4], [0, 2], [0, 5]]);
    store.referenceAssetId = 'ref';
    expect(store.validateShots()).toBe(true);
  });

  it('检测等待期间换了参考视频，丢弃旧结果', async () => {
    seedAssets();
    let resolve!: (v: typeof sceneResult) => void;
    const spy = vi.spyOn(apiClient, 'detectShots')
      .mockReturnValueOnce(new Promise((r) => { resolve = r; }))
      .mockReturnValue(new Promise(() => {})); // 重拆的那次一直不回
    const store = useReplicateStore();
    store.referenceAssetId = 'ref';
    const p = store.autoSplitShots();
    store.referenceAssetId = 'src';
    resolve(sceneResult);
    expect(await p).toBe(false);
    expect(store.shots).toHaveLength(2); // ref 的 3 镜结果没被用上
    expect(spy).toHaveBeenLastCalledWith('src');
  });

  it('素材比镜头短时直接标红，提交前校验拦住，不悄悄缩短成片', () => {
    seedAssets(); // src 只有 5s
    const store = useReplicateStore();
    store.referenceAssetId = 'ref';
    store.shots = [
      { shot_id: 'a', reference_start_seconds: 0, reference_end_seconds: 6, source_asset_id: '', source_start_seconds: 0, source_end_seconds: 0 },
      { shot_id: 'b', reference_start_seconds: 6, reference_end_seconds: 8, source_asset_id: '', source_start_seconds: 0, source_end_seconds: 0 },
    ];
    store.applySourceToAll('src');
    expect(store.shotValidationErrors.map((e) => e.shot_id)).toEqual(['a']);
    expect(store.shotValidationErrors[0].message).toContain('成片会变短');
    expect(store.validateShots()).toBe(false);
  });

  it('拆分进行中换参考视频：旧结果丢弃，结束后自动拆新的', async () => {
    seedAssets();
    const resolvers: Array<(v: any) => void> = [];
    const spy = vi.spyOn(apiClient, 'detectShots').mockImplementation(
      () => new Promise((r) => { resolvers.push(r); }),
    );
    const store = useReplicateStore();
    store.setReferenceAsset('ref');
    expect(spy).toHaveBeenCalledTimes(1);
    store.setReferenceAsset('src'); // 进行中，排队
    expect(spy).toHaveBeenCalledTimes(1);
    resolvers[0](sceneResult);
    await vi.waitFor(() => expect(spy).toHaveBeenCalledTimes(2));
    expect(spy).toHaveBeenLastCalledWith('src');
    resolvers[1]({ ...sceneResult, asset_id: 'src', duration: 5, shots: [{ start: 0, end: 2.5 }, { start: 2.5, end: 5 }] });
    await vi.waitFor(() => expect(store.isDetectingShots).toBe(false));
    expect(store.shots.map((s) => s.reference_end_seconds)).toEqual([2.5, 5]);
  });

  it('素材只比镜头短不到 0.05s 时不标红（和提交校验同一阈值）', () => {
    seedAssets(); // src 5s
    const store = useReplicateStore();
    store.referenceAssetId = 'ref';
    store.shots = [
      { shot_id: 'a', reference_start_seconds: 0, reference_end_seconds: 5.03, source_asset_id: '', source_start_seconds: 0, source_end_seconds: 0 },
    ];
    store.applySourceToAll('src');
    expect(store.shotValidationErrors).toEqual([]);
    expect(store.validateShots()).toBe(true);
  });

  it('拆分进行中不能提交渲染', async () => {
    seedAssets();
    const store = useReplicateStore();
    store.referenceAssetId = 'ref';
    store.isDetectingShots = true;
    expect(await store.submitTask()).toBeNull();
    expect(store.isSubmitting).toBe(false);
  });

  it('拆分进行中不能改分镜表，也不能批量选素材', () => {
    seedAssets();
    const store = useReplicateStore();
    store.isDetectingShots = true;
    store.addShot();
    store.removeShot('shot_001');
    store.applySourceToAll('src');
    expect(store.shots).toHaveLength(2);
    expect(store.shots.every((s) => !s.source_asset_id)).toBe(true);
  });

  it('检测接口报错时给提示，分镜表不变', async () => {
    seedAssets();
    vi.spyOn(apiClient, 'detectShots').mockRejectedValue(new Error('拆分镜头超时'));
    const store = useReplicateStore();
    store.referenceAssetId = 'ref';
    expect(await store.autoSplitShots()).toBe(false);
    expect(store.shots).toHaveLength(2);
  });
});
