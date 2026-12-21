// @vitest-environment happy-dom
/**
 * P1-6：爆款复刻页「导入参考视频」按钮。
 * 复用 useAssetImport 的导入逻辑，导入成功后自动把新导入的素材设为参考视频；失败给中文提示。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import ReferencePlayer from '../components/replicate/ReferencePlayer.vue';
import { useReplicateStore } from '../stores/replicate-store';
import { useAssetStore } from '../stores/asset-store';
import { useAppStore } from '../stores/app-state';
import { apiClient } from '../services/api-client';
import { desktopBridge } from '../services/desktop-bridge';
import type { VideoAsset } from '../types/api';

function asset(id: string, path: string, extra: Partial<VideoAsset> = {}): VideoAsset {
  return {
    id,
    asset_id: id,
    path,
    name: path.split('\\').pop()!,
    duration: 12.4,
    duration_seconds: 12.4,
    width: 720,
    height: 1280,
    fps: 25,
    size_bytes: 1000,
    ...extra,
  };
}

function findImportBtn(wrapper: ReturnType<typeof mount>) {
  return wrapper.get('[data-testid="import-reference-video"]');
}

describe('ReferencePlayer 导入参考视频', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
  });
  afterEach(() => vi.restoreAllMocks());

  it('有「导入参考视频」按钮', () => {
    const wrapper = mount(ReferencePlayer);
    expect(findImportBtn(wrapper).text()).toContain('导入参考视频');
  });

  it('参考视频按需加载，换片和卸载停止并清空旧媒体', async () => {
    useAssetStore().assets = [asset('lazy1', '/one', { media_url: '/signed/one' }),
      asset('lazy2', '/two', { media_url: '/signed/two' })];
    const store = useReplicateStore();
    store.referenceAssetId = 'lazy1';
    const pause = vi.spyOn(HTMLMediaElement.prototype, 'pause');
    const load = vi.spyOn(HTMLMediaElement.prototype, 'load');
    const wrapper = mount(ReferencePlayer);
    expect(wrapper.get('video').attributes('preload')).toBe('none');
    store.referenceAssetId = 'lazy2';
    await flushPromises();
    expect(pause).toHaveBeenCalled();
    expect(load).toHaveBeenCalled();
    const element = wrapper.get('video').element;
    wrapper.unmount();
    expect(element.getAttribute('src')).toBeNull();
  });

  it('导入成功后自动把新导入的素材选为参考视频，并同步分辨率/帧率/时长', async () => {
    const assetStore = useAssetStore();
    assetStore.assets = [asset('old_01', 'D:\\素材\\旧.mp4')];
    vi.spyOn(desktopBridge, 'pickFiles').mockResolvedValue(['D:\\素材\\爆款.mp4']);
    const importSpy = vi
      .spyOn(apiClient, 'importAssets')
      .mockResolvedValue({ items: [asset('new_01', 'D:\\素材\\爆款.mp4')], errors: [] });

    const wrapper = mount(ReferencePlayer);
    await findImportBtn(wrapper).trigger('click');
    await flushPromises();

    const store = useReplicateStore();
    expect(importSpy).toHaveBeenCalledWith(['D:\\素材\\爆款.mp4']);
    expect(store.referenceAssetId).toBe('new_01');
    expect(store.options.width).toBe(720);
    expect(store.options.height).toBe(1280);
    expect(store.options.fps).toBe(25);
    expect(store.options.target_duration_seconds).toBe(12);
    expect((wrapper.get('select').element as HTMLSelectElement).value).toBe('new_01');
  });

  it('取消选择文件时不改参考视频', async () => {
    const store = useReplicateStore();
    useAssetStore().assets = [asset('old_01', 'D:\\素材\\旧.mp4')];
    store.referenceAssetId = 'old_01';
    vi.spyOn(desktopBridge, 'pickFiles').mockResolvedValue([]);
    const importSpy = vi.spyOn(apiClient, 'importAssets');

    const wrapper = mount(ReferencePlayer);
    await findImportBtn(wrapper).trigger('click');
    await flushPromises();

    expect(importSpy).not.toHaveBeenCalled();
    expect(store.referenceAssetId).toBe('old_01');
  });

  it('导入失败给中文提示，参考视频不变', async () => {
    const store = useReplicateStore();
    const assetStore = useAssetStore();
    const appStore = useAppStore();
    assetStore.assets = [asset('old_01', 'D:\\素材\\旧.mp4')];
    store.referenceAssetId = 'old_01';
    const toastSpy = vi.spyOn(appStore, 'addToast');
    vi.spyOn(desktopBridge, 'pickFiles').mockResolvedValue(['D:\\素材\\坏.mp4']);
    vi.spyOn(apiClient, 'importAssets').mockRejectedValue(new Error('ffprobe 解析失败'));

    const wrapper = mount(ReferencePlayer);
    await findImportBtn(wrapper).trigger('click');
    await flushPromises();

    expect(store.referenceAssetId).toBe('old_01');
    expect(toastSpy).toHaveBeenCalledWith(
      expect.objectContaining({ type: 'error', title: '素材导入失败', message: 'ffprobe 解析失败' }),
    );
  });
});
