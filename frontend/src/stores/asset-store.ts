import { defineStore } from 'pinia';
import { ref, computed } from 'vue';
import type { AssetQuality, VideoAsset, ImportErrorItem } from '../types/api';
import { apiClient } from '../services/api-client';
import { desktopBridge } from '../services/desktop-bridge';
import { useAppStore } from './app-state';

export const useAssetStore = defineStore('assets', () => {
  const assets = ref<VideoAsset[]>([]);
  const selectedIds = ref<Set<string>>(new Set());
  const isImporting = ref(false);
  const lastImportErrors = ref<ImportErrorItem[]>([]);
  const qualityByAsset = ref<Record<string, AssetQuality>>({});
  const isAssessingQuality = ref(false);
  const qualityAssessmentProgress = ref<{ completed: number; total: number } | null>(null);

  const appStore = useAppStore();

  const assetList = computed(() => assets.value);
  const selectedAssets = computed(() =>
    assets.value.filter((a) => selectedIds.value.has(a.id))
  );

  function getAssetById(id: string): VideoAsset | undefined {
    if (!id) return undefined;
    const cleanId = String(id).trim();
    return assets.value.find((a) => a.id === cleanId || a.asset_id === cleanId);
  }

  function toggleSelect(id: string) {
    if (selectedIds.value.has(id)) {
      selectedIds.value.delete(id);
    } else {
      selectedIds.value.add(id);
    }
  }

  function selectAll() {
    if (selectedIds.value.size === assets.value.length) {
      selectedIds.value.clear();
    } else {
      selectedIds.value = new Set(assets.value.map((a) => a.id));
    }
  }

  function clearSelection() {
    selectedIds.value.clear();
  }

  async function assessQuality(ids: string[]): Promise<number> {
    const cleanIds = [...new Set(ids.filter(Boolean))];
    if (!cleanIds.length || isAssessingQuality.value) return 0;
    isAssessingQuality.value = true;
    qualityAssessmentProgress.value = { completed: 0, total: cleanIds.length };
    try {
      let completed = 0;
      let failed = 0;
      let assessed = 0;
      for (let i = 0; i < cleanIds.length; i += 4) {
        const response = await apiClient.analyzeAssetQuality(cleanIds.slice(i, i + 4));
        for (const item of response.items) {
          if (item.error) {
            failed += 1;
            continue;
          }
          qualityByAsset.value[item.asset_id] = item;
          assessed += 1;
        }
        completed += response.items.length;
        qualityAssessmentProgress.value = { completed, total: cleanIds.length };
      }
      appStore.addToast({
        type: failed ? 'warning' : 'success',
        title: failed ? '部分素材未能评估' : '画质评估完成',
        message: `已评估 ${assessed} 个，失败 ${failed} 个`,
      });
      return assessed;
    } catch (err) {
      appStore.addToast({
        type: 'error',
        title: '画质评估失败',
        message: (err as Error).message || '本地分析接口不可用',
      });
      return 0;
    } finally {
      isAssessingQuality.value = false;
      qualityAssessmentProgress.value = null;
    }
  }

  // 导入本地文件路径
  async function importFromPaths(paths: string[]): Promise<boolean> {
    if (!paths || paths.length === 0) return false;

    // 过滤出未重复导入的路径，并记录重复项
    const existingPaths = new Set(assets.value.map((a) => a.path));
    const duplicatePaths: string[] = [];
    const newPaths: string[] = [];

    for (const p of paths) {
      if (existingPaths.has(p)) {
        duplicatePaths.push(p);
      } else {
        newPaths.push(p);
      }
    }

    if (duplicatePaths.length > 0) {
      const names = duplicatePaths.map((p) => p.split(/[\\/]/).pop()).join('、');
      appStore.addToast({
        type: 'info',
        title: '已跳过重复素材',
        message: `以下文件已在素材库中：${names}`,
        duration: 4000,
      });
    }

    if (newPaths.length === 0) {
      return false;
    }

    isImporting.value = true;
    lastImportErrors.value = [];

    try {
      const response = await apiClient.importAssets(newPaths);

      if (response.items && response.items.length > 0) {
        // 追加新导入素材
        assets.value.push(...response.items);
        appStore.addToast({
          type: 'success',
          title: '素材导入成功',
          message: `成功解析并导入 ${response.items.length} 个视频文件`,
        });
      }

      if (response.errors && response.errors.length > 0) {
        lastImportErrors.value = response.errors;
        const errDetails = response.errors.map((e) => `${e.path.split(/[\\/]/).pop()}: ${e.message}`).join('; ');
        appStore.addToast({
          type: 'warning',
          title: '部分素材无法导入',
          message: errDetails,
          duration: 6000,
        });
      }

      return response.items.length > 0;
    } catch (err) {
      appStore.addToast({
        type: 'error',
        title: '素材导入失败',
        message: (err as Error).message || '接口调用异常',
      });
      return false;
    } finally {
      isImporting.value = false;
    }
  }

  // 通过桌面对话框选择并导入
  async function pickAndImport(): Promise<void> {
    try {
      const paths = await desktopBridge.pickFiles({
        extensions: ['mp4', 'mov', 'mkv', 'avi', 'm4v'],
      });
      if (paths && paths.length > 0) {
        await importFromPaths(paths);
      }
    } catch (err) {
      appStore.addToast({
        type: 'error',
        title: '打开文件选择器失败',
        message: (err as Error).message,
      });
    }
  }

  // 拖拽文件导入
  async function handleDroppedFiles(files: File[]): Promise<void> {
    try {
      const paths = await desktopBridge.resolveDroppedFiles(files);
      if (paths && paths.length > 0) {
        await importFromPaths(paths);
      }
    } catch (err) {
      appStore.addToast({
        type: 'error',
        title: '解析拖放文件失败',
        message: (err as Error).message,
      });
    }
  }

  // 单个移除（仅移除项目引用，不删除磁盘文件）
  function removeAsset(id: string) {
    assets.value = assets.value.filter((a) => a.id !== id);
    selectedIds.value.delete(id);
    appStore.addToast({
      type: 'info',
      title: '已移除素材引用',
      message: '仅从当前项目中移除，未删除本地磁盘文件',
      duration: 2500,
    });
  }

  // 批量移除
  function removeSelected() {
    const count = selectedIds.value.size;
    if (count === 0) return;

    assets.value = assets.value.filter((a) => !selectedIds.value.has(a.id));
    selectedIds.value.clear();

    appStore.addToast({
      type: 'info',
      title: '批量移除完成',
      message: `已移除 ${count} 个素材引用`,
      duration: 2500,
    });
  }

  return {
    assets,
    selectedIds,
    isImporting,
    lastImportErrors,
    qualityByAsset,
    isAssessingQuality,
    qualityAssessmentProgress,
    assetList,
    selectedAssets,
    getAssetById,
    toggleSelect,
    selectAll,
    clearSelection,
    assessQuality,
    importFromPaths,
    pickAndImport,
    handleDroppedFiles,
    removeAsset,
    removeSelected,
  };
});
