import { describe, it, expect, beforeEach } from 'vitest';
import { setActivePinia, createPinia } from 'pinia';
import { useAssetStore } from '../stores/asset-store';
import { apiClient } from '../services/api-client';

describe('素材管理与导入错误测试', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    apiClient.setMockEnabled(true);
  });

  it('成功导入正常素材', async () => {
    const store = useAssetStore();
    const ok = await store.importFromPaths(['D:\\素材\\口播_01.mp4', 'D:\\素材\\空镜_02.mp4']);
    expect(ok).toBe(true);
    expect(store.assets.length).toBe(2);
    expect(store.assets[0].name).toBe('口播_01.mp4');
    expect(store.lastImportErrors.length).toBe(0);
  });

  it('检测并跳过重复导入素材', async () => {
    const store = useAssetStore();
    await store.importFromPaths(['D:\\素材\\视频A.mp4']);
    expect(store.assets.length).toBe(1);

    // 再次导入同一个路径
    const ok = await store.importFromPaths(['D:\\素材\\视频A.mp4']);
    expect(ok).toBe(false);
    expect(store.assets.length).toBe(1);
  });

  it('批量导入包含坏素材时，正常素材成功导入且逐项记录坏文件错误', async () => {
    const store = useAssetStore();
    const ok = await store.importFromPaths([
      'D:\\素材\\正常视频.mp4',
      'D:\\素材\\bad_corrupt_file.mp4',
    ]);

    expect(ok).toBe(true);
    // 正常视频成功导入
    expect(store.assets.some((a) => a.name === '正常视频.mp4')).toBe(true);
    // 坏素材记录逐项错误
    expect(store.lastImportErrors.length).toBe(1);
    expect(store.lastImportErrors[0].code).toBe('INVALID_CODEC');
  });

  it('多选与批量移除素材引用', async () => {
    const store = useAssetStore();
    await store.importFromPaths(['D:\\素材\\1.mp4', 'D:\\素材\\2.mp4', 'D:\\素材\\3.mp4']);
    expect(store.assets.length).toBe(3);

    // 全选
    store.selectAll();
    expect(store.selectedIds.size).toBe(3);

    // 移除选中的
    store.removeSelected();
    expect(store.assets.length).toBe(0);
    expect(store.selectedIds.size).toBe(0);
  });
});
