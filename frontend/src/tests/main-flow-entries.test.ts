/**
 * 第 3 步「恢复主流程入口」回归：
 * - 批量混剪空状态 / header 有「导入视频」「选择文件夹」，点击真的调到 assetStore 的导入方法
 * - 拖放区走 assetStore.handleDroppedFiles
 * - 侧栏收敛为主入口，专业流程从首页 workflow 进入
 * - ReplicateView ↔ HypitView 互跳
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createPinia, setActivePinia } from 'pinia';
import { flushPromises, mount } from '@vue/test-utils';
import { apiClient } from '../services/api-client';
import { desktopBridge } from '../services/desktop-bridge';
import { useAppStore } from '../stores/app-state';
import { useAssetStore } from '../stores/asset-store';
import { useRemixStore } from '../stores/remix-store';
import AssetSelectorList from '../components/remix/AssetSelectorList.vue';
import RemixStrategyForm from '../components/remix/RemixStrategyForm.vue';
import Sidebar from '../components/common/Sidebar.vue';
import ReplicateView from '../views/ReplicateView.vue';
import HypitView from '../views/HypitView.vue';
import { CREATION_WORKFLOWS } from '../data/creation-workflows';

function fakeAsset(id: string, path: string) {
  return {
    id, asset_id: id, name: path.split('\\').pop(), path,
    duration_seconds: 3, width: 1080, height: 1920,
  } as any;
}

beforeEach(() => {
  setActivePinia(createPinia());
  // 任何漏网的网络请求都直接失败，避免测试真的连后端
  vi.spyOn(globalThis, 'fetch').mockRejectedValue(new Error('offline in test'));
});
afterEach(() => {
  vi.restoreAllMocks();
});

describe('批量混剪：素材导入入口', () => {
  it('空状态显示新文案和导入按钮，点「导入视频」调用 assetStore.pickAndImport', async () => {
    const assetStore = useAssetStore();
    const pick = vi.spyOn(assetStore, 'pickAndImport').mockResolvedValue();
    const wrapper = mount(AssetSelectorList);

    expect(wrapper.text()).toContain('点「导入视频」或把视频拖到这里');
    const btn = wrapper.get('[data-testid="empty-import-videos"]');
    await btn.trigger('click');
    await flushPromises();
    expect(pick).toHaveBeenCalledTimes(1);
  });

  it('header 也有导入按钮；导入后的新素材自动进混剪序列', async () => {
    const assetStore = useAssetStore();
    const remixStore = useRemixStore();
    vi.spyOn(assetStore, 'pickAndImport').mockImplementation(async () => {
      assetStore.assets.push(fakeAsset('a1', 'D:\\m\\a.mp4'));
    });
    const wrapper = mount(AssetSelectorList);

    await wrapper.get('[data-testid="header-import-videos"]').trigger('click');
    await flushPromises();
    expect(remixStore.orderedAssetIds).toEqual(['a1']);
  });

  it('「选择文件夹」：选目录 → 扫描 → importFromPaths 导入扫到的文件', async () => {
    const assetStore = useAssetStore();
    vi.spyOn(desktopBridge, 'pickDirectory').mockResolvedValue('D:\\素材');
    const scan = vi.spyOn(apiClient, 'scanAssets').mockResolvedValue({
      state: 'ready', root: 'D:\\素材', scanned: 2, valid: 2, failed: 0, total_duration: 6,
      files: [
        { asset_id: 'x', name: 'a.mp4', path: 'D:\\素材\\a.mp4' },
        { asset_id: 'y', name: 'b.mp4', path: 'D:\\素材\\b.mp4' },
      ],
      errors: [], truncated: false,
    });
    const importFromPaths = vi.spyOn(assetStore, 'importFromPaths').mockResolvedValue(true);
    const wrapper = mount(AssetSelectorList);

    await wrapper.get('[data-testid="empty-import-folder"]').trigger('click');
    await flushPromises();
    expect(scan).toHaveBeenCalledWith('D:\\素材');
    expect(importFromPaths).toHaveBeenCalledWith(['D:\\素材\\a.mp4', 'D:\\素材\\b.mp4']);
  });

  it('文件夹里没有视频时给提示，不调用导入', async () => {
    const assetStore = useAssetStore();
    const appStore = useAppStore();
    vi.spyOn(desktopBridge, 'pickDirectory').mockResolvedValue('D:\\空');
    vi.spyOn(apiClient, 'scanAssets').mockResolvedValue({
      state: 'empty', root: 'D:\\空', scanned: 0, valid: 0, failed: 0, total_duration: 0,
      files: [], errors: [], truncated: false,
    });
    const importFromPaths = vi.spyOn(assetStore, 'importFromPaths');
    const toast = vi.spyOn(appStore, 'addToast');
    const wrapper = mount(AssetSelectorList);

    await wrapper.get('[data-testid="empty-import-folder"]').trigger('click');
    await flushPromises();
    expect(importFromPaths).not.toHaveBeenCalled();
    expect(toast).toHaveBeenCalledWith(expect.objectContaining({ title: '这个文件夹里没有可用视频' }));
  });

  it('拖放到素材卡片走 assetStore.handleDroppedFiles', async () => {
    const assetStore = useAssetStore();
    const dropped = vi.spyOn(assetStore, 'handleDroppedFiles').mockResolvedValue();
    const wrapper = mount(AssetSelectorList);
    const file = new File(['x'], 'a.mp4', { type: 'video/mp4' });

    await wrapper.get('[data-testid="asset-dropzone"]').trigger('drop', { dataTransfer: { files: [file] } });
    await flushPromises();
    expect(dropped).toHaveBeenCalledWith([file]);
  });

  it('零素材提交的提示里说明去哪里导入', async () => {
    const remixStore = useRemixStore();
    remixStore.validationErrors = { assets: '请至少选择 1 个有效素材作为混剪源片段' };
    const wrapper = mount(RemixStrategyForm);
    const tip = wrapper.get('[data-testid="asset-error-tip"]').text();
    expect(tip).toContain('请至少选择 1 个有效素材');
    expect(tip).toContain('导入视频');
  });
});

describe('侧栏入口', () => {
  it('主导航保留创作主入口，爆款复刻由首页 workflow 进入', async () => {
    const appStore = useAppStore();
    const wrapper = mount(Sidebar);

    expect(wrapper.text()).not.toContain('新建混剪');
    expect(wrapper.findAll('[data-view]').map(item => item.attributes('data-view')))
      .toEqual(['creation-home', 'direct-gen', 'projects', 'assets', 'tasks', 'local-ops', 'settings']);
    expect(wrapper.get('[data-view="creation-home"] .nav-label').text()).toBe('创作工作台');
    expect(wrapper.findAll('[data-testid="toggle-session-list"]')).toHaveLength(1);
    expect(wrapper.findAll('[data-testid="toggle-project-list"]')).toHaveLength(1);
    expect(wrapper.find('[data-view="mix"]').exists()).toBe(false);
    expect(wrapper.find('[data-view="replicate"]').exists()).toBe(false);
    expect(CREATION_WORKFLOWS.find(item => item.id === 'mix')?.targetView).toBe('mix');
    expect(CREATION_WORKFLOWS.find(item => item.id === 'replicate')?.targetView).toBe('replicate');

    const settings = wrapper.get('.sidebar-footer [data-view="settings"]');
    expect(settings.text()).toContain('设置');
    await settings.trigger('click');
    expect(appStore.currentView).toBe('settings');
    // 桥状态仍在
    expect(wrapper.find('.sidebar-footer').text()).toMatch(/本地模式|桌面桥未就绪/);
  });

  it('在复刻与工程模式页时侧栏高亮创作工作台', async () => {
    const appStore = useAppStore();
    appStore.currentView = 'hypit';
    const wrapper = mount(Sidebar);
    const active = wrapper.findAll('.nav-item.active');
    expect(active).toHaveLength(1);
    expect(active[0].text()).toContain('创作工作台');
    appStore.currentView = 'replicate';
    await flushPromises();
    expect(wrapper.get('.nav-item.active').text()).toContain('创作工作台');
  });
});

describe('爆款复刻 ↔ 专家模式', () => {
  // P5：推荐页默认 Hypit 向导，「逐镜复刻」改名「快速模式（不用 Hypit）」，
  // 专家模式（工程门禁）收进标题行右侧「⋯」菜单。原断言写死的是 P5 之前的文案。
  it('入口按做的事命名：Hypit 推荐 / 快速模式（P5）', async () => {
    vi.spyOn(apiClient, 'getHypitStatus').mockResolvedValue({ ok: true, enabled: false, reason: '' } as any);
    const wrapper = mount(ReplicateView, {
      global: { stubs: { ReferencePlayer: true, ShotMappingEditor: true } },
    });
    await flushPromises();
    const text = wrapper.find('.view-header').text();
    expect(text).toContain('Hypit 智能复刻（推荐）');
    expect(text).toContain('快速模式（不用 Hypit）');
    expect(wrapper.find('[data-testid="replicate-more-trigger"]').exists()).toBe(true);
    expect(text).not.toMatch(/全量工程|高级 \/ 工程模式/);
  });

  it('专家模式收在「⋯」菜单里，展开后点了跳 hypit', async () => {
    vi.spyOn(apiClient, 'getHypitStatus').mockResolvedValue({ ok: true, enabled: false, reason: '' } as any);
    const appStore = useAppStore();
    const wrapper = mount(ReplicateView, {
      global: { stubs: { ReferencePlayer: true, ShotMappingEditor: true } },
    });
    await flushPromises();
    // 入口不再占标题行主位：先展开「⋯」
    expect(wrapper.find('[data-testid="open-hypit-advanced"]').exists()).toBe(false);
    await wrapper.get('[data-testid="replicate-more-trigger"]').trigger('click');
    await wrapper.get('[data-testid="open-hypit-advanced"]').trigger('click');
    expect(appStore.currentView).toBe('hypit');
  });

  it('HypitView 有返回按钮，点了回 replicate', async () => {
    const appStore = useAppStore();
    appStore.currentView = 'hypit';
    const wrapper = mount(HypitView);
    await flushPromises();
    await wrapper.get('[data-testid="back-to-replicate"]').trigger('click');
    expect(appStore.currentView).toBe('replicate');
  });
});
