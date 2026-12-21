import { describe, it, expect, beforeEach } from 'vitest';
import { setActivePinia, createPinia } from 'pinia';
import { useRemixStore } from '../stores/remix-store';
import { apiClient } from '../services/api-client';

describe('批量混剪参数边界与提交防重测试（契约对齐）', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    apiClient.setMockEnabled(true);
  });

  it('未添加素材时校验失败并提示错误定位', () => {
    const store = useRemixStore();
    store.clearAssets();
    const valid = store.validateForm();
    expect(valid).toBe(false);
    expect(store.validationErrors.assets).toBeDefined();
  });

  it('目标时长边界校验（1.0 ~ 900.0 秒）', () => {
    const store = useRemixStore();
    store.addAsset('asset_001');
    store.outputDir = 'D:\\测试输出';

    // 下限越界
    store.options.target_duration_seconds = 0.5;
    expect(store.validateForm()).toBe(false);
    expect(store.validationErrors.target_duration).toContain('1～900 秒');

    // 上限越界 (契约上限 900)
    store.options.target_duration_seconds = 901;
    expect(store.validateForm()).toBe(false);
    expect(store.validationErrors.target_duration).toContain('不得超过 900 秒');

    // 合法边界值
    store.options.target_duration_seconds = 1.0;
    store.options.output_count = 1;
    store.options.width = 1080;
    store.options.height = 1920;
    store.options.fps = 30;
    expect(store.validateForm()).toBe(true);

    store.options.target_duration_seconds = 900.0;
    expect(store.validateForm()).toBe(true);
  });

  it('出片数量边界校验（1 ~ 20 整数）', () => {
    const store = useRemixStore();
    store.addAsset('asset_001');
    store.outputDir = 'D:\\测试输出';
    store.options.target_duration_seconds = 15;

    // 小于 1
    store.options.output_count = 0;
    expect(store.validateForm()).toBe(false);
    expect(store.validationErrors.output_count).toContain('1～20 条');

    // 契约上限 20（超标 21）
    store.options.output_count = 21;
    expect(store.validateForm()).toBe(false);
    expect(store.validationErrors.output_count).toContain('上限为 20 条');

    // 非整数
    store.options.output_count = 2.5;
    expect(store.validateForm()).toBe(false);
    expect(store.validationErrors.output_count).toContain('必须为整数');

    // 合法上限
    store.options.output_count = 20;
    expect(store.validateForm()).toBe(true);
  });

  it('分辨率宽高校验（256 ~ 3840 且必须为偶数与整数）', () => {
    const store = useRemixStore();
    store.addAsset('asset_001');
    store.outputDir = 'D:\\测试输出';
    store.options.target_duration_seconds = 15;
    store.options.output_count = 1;

    // 尺寸过小 (< 256)
    store.options.width = 254;
    store.options.height = 1920;
    expect(store.validateForm()).toBe(false);
    expect(store.validationErrors.dimensions).toContain('256～3840');

    // 尺寸过大 (> 3840)
    store.options.width = 3842;
    expect(store.validateForm()).toBe(false);
    expect(store.validationErrors.dimensions).toContain('256～3840');

    // 奇数尺寸（违反 H.264 yuv420p 要求）
    store.options.width = 1080;
    store.options.height = 1921; // 奇数
    expect(store.validateForm()).toBe(false);
    expect(store.validationErrors.dimensions).toContain('必须为偶数');

    store.options.width = 1081; // 奇数
    store.options.height = 1920;
    expect(store.validateForm()).toBe(false);
    expect(store.validationErrors.dimensions).toContain('必须为偶数');

    // 非整数尺寸
    store.options.width = 1080.5;
    store.options.height = 1920;
    expect(store.validateForm()).toBe(false);
    expect(store.validationErrors.dimensions).toContain('必须为整数');

    // 合法尺寸
    store.options.width = 1080;
    store.options.height = 1920;
    expect(store.validateForm()).toBe(true);
  });

  it('帧率 FPS 边界校验（1 ~ 60 整数）', () => {
    const store = useRemixStore();
    store.addAsset('asset_001');
    store.outputDir = 'D:\\测试输出';
    store.options.target_duration_seconds = 15;
    store.options.output_count = 1;
    store.options.width = 1080;
    store.options.height = 1920;

    // 帧率 0
    store.options.fps = 0;
    expect(store.validateForm()).toBe(false);
    expect(store.validationErrors.fps).toContain('1～60 FPS');

    // 帧率 61
    store.options.fps = 61;
    expect(store.validateForm()).toBe(false);
    expect(store.validationErrors.fps).toContain('1～60 FPS');

    // 帧率非整数
    store.options.fps = 29.97;
    expect(store.validateForm()).toBe(false);
    expect(store.validationErrors.fps).toContain('1～60 FPS');

    // 合法帧率
    store.options.fps = 30;
    expect(store.validateForm()).toBe(true);
    store.options.fps = 60;
    expect(store.validateForm()).toBe(true);
  });

  it('连续点击防抖：在正在提交中时只发起一次任务请求', async () => {
    const store = useRemixStore();
    store.addAsset('asset_001');
    store.options.target_duration_seconds = 15;

    // 手动置为 isSubmitting
    store.isSubmitting = true;
    const res = await store.submitTask();
    expect(res).toBeNull(); // 拦截二次提交
  });

  it('参数状态在视图切换后依然保留', () => {
    const store = useRemixStore();
    store.options.golden_three_seconds = false;
    store.options.micro_zoom = true;
    store.options.output_count = 5;

    // 重新获取 store 实例验证状态保持
    const storeReaccessed = useRemixStore();
    expect(storeReaccessed.options.golden_three_seconds).toBe(false);
    expect(storeReaccessed.options.micro_zoom).toBe(true);
    expect(storeReaccessed.options.output_count).toBe(5);
  });
});
