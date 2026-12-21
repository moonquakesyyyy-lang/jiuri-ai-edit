import { describe, it, expect, beforeEach } from 'vitest';
import { setActivePinia, createPinia } from 'pinia';
import { useReplicateStore } from '../stores/replicate-store';
import { useAssetStore } from '../stores/asset-store';
import { apiClient } from '../services/api-client';

describe('逐镜复刻分镜映射与区间合法性测试', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    apiClient.setMockEnabled(true);
  });

  it('未选择参考视频时拒绝提交', () => {
    const store = useReplicateStore();
    store.referenceAssetId = null;
    const valid = store.validateShots();
    expect(valid).toBe(false);
  });

  it('分镜未分配源素材时定位错误', () => {
    const store = useReplicateStore();
    store.referenceAssetId = 'ref_01';
    store.shots = [
      {
        shot_id: 'shot_001',
        reference_start_seconds: 0,
        reference_end_seconds: 3,
        source_asset_id: '', // 未分配
        source_start_seconds: 0,
        source_end_seconds: 3,
      },
    ];

    const valid = store.validateShots();
    expect(valid).toBe(false);
    expect(store.shotValidationErrors.some((e) => e.field === 'source_asset')).toBe(true);
  });

  it('区间时间结束小于等于开始时报错定位', () => {
    const store = useReplicateStore();
    store.referenceAssetId = 'ref_01';
    store.shots = [
      {
        shot_id: 'shot_001',
        reference_start_seconds: 5,
        reference_end_seconds: 2, // 倒置
        source_asset_id: 'src_01',
        source_start_seconds: 0,
        source_end_seconds: 3,
      },
    ];

    const valid = store.validateShots();
    expect(valid).toBe(false);
    expect(store.shotValidationErrors.some((e) => e.field === 'reference_range')).toBe(true);
  });

  it('分镜与源素材映射均合法时通过校验', () => {
    const store = useReplicateStore();
    const assetStore = useAssetStore();
    assetStore.assets = [
      {
        id: 'src_01',
        asset_id: 'src_01',
        path: 'D:\\素材\\1.mp4',
        name: '1.mp4',
        duration: 10,
        duration_seconds: 10,
        width: 1080,
        height: 1920,
        fps: 30,
        size_bytes: 1000000,
      },
    ];

    store.referenceAssetId = 'src_01';
    store.shots = [
      {
        shot_id: 'shot_001',
        reference_start_seconds: 0,
        reference_end_seconds: 3,
        source_asset_id: 'src_01',
        source_start_seconds: 1,
        source_end_seconds: 4,
      },
    ];

    const valid = store.validateShots();
    expect(valid).toBe(true);
    expect(store.shotValidationErrors.length).toBe(0);
  });
});
