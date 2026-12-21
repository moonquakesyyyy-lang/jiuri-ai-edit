import { ref } from 'vue';
import { useAssetStore } from '@/stores/asset-store';
import { useAppStore } from '@/stores/app-state';
import { apiClient } from '@/services/api-client';
import { desktopBridge } from '@/services/desktop-bridge';

/**
 * 素材导入入口（按钮 + 文件夹 + 拖放），供批量混剪等页面复用。
 *
 * 只是把 assetStore 现有的导入能力接到页面上：
 * - 「导入视频」→ assetStore.pickAndImport()
 * - 「选择文件夹」→ 选目录 → POST /assets/scan 读回真实文件 → assetStore.importFromPaths()
 *   （目录不能直接塞给 importAssets，后端会把目录当成单个文件）
 * - 拖放 → assetStore.handleDroppedFiles()（与 AssetGrid.vue 同一套逻辑）
 *
 * 导入成功 / 部分失败 / 重复的 toast 由 assetStore 统一发；这里只补扫描阶段的提示。
 * onImported 收到本次新增素材的 id，调用方可以据此把素材直接加进序列。
 */
export function useAssetImport(options: { onImported?: (ids: string[]) => void } = {}) {
  const assetStore = useAssetStore();
  const appStore = useAppStore();
  const isDragOver = ref(false);
  const isScanning = ref(false);

  function snapshotIds(): Set<string> {
    return new Set(assetStore.assets.map((a) => a.id));
  }

  function reportNew(before: Set<string>) {
    const added = assetStore.assets.map((a) => a.id).filter((id) => id && !before.has(id));
    if (added.length > 0) options.onImported?.(added);
  }

  async function importVideos(): Promise<void> {
    const before = snapshotIds();
    await assetStore.pickAndImport();
    reportNew(before);
  }

  async function importFolder(): Promise<void> {
    let dir: string | null = null;
    try {
      dir = await desktopBridge.pickDirectory();
    } catch (err) {
      appStore.addToast({ type: 'error', title: '打开文件夹选择器失败', message: (err as Error).message });
      return;
    }
    if (!dir) return;

    isScanning.value = true;
    try {
      const res = await apiClient.scanAssets(dir);
      const list = res.files?.length ? res.files : (res.assets ?? []);
      const paths = list.map((f) => f.path).filter((p): p is string => Boolean(p));
      if (res.state === 'error') {
        appStore.addToast({ type: 'error', title: '扫描文件夹失败', message: res.message || '扫描失败' });
        return;
      }
      if (paths.length === 0) {
        appStore.addToast({
          type: 'warning',
          title: '这个文件夹里没有可用视频',
          message: '支持 MP4、MOV、MKV 等格式，可以换个文件夹，或点「导入视频」逐个选择',
        });
        return;
      }
      const before = snapshotIds();
      await assetStore.importFromPaths(paths);
      reportNew(before);
    } catch (err) {
      appStore.addToast({ type: 'error', title: '扫描文件夹失败', message: (err as Error).message });
    } finally {
      isScanning.value = false;
    }
  }

  function onDragOver(e: DragEvent) {
    e.preventDefault();
    isDragOver.value = true;
  }

  function onDragLeave(e: DragEvent) {
    e.preventDefault();
    isDragOver.value = false;
  }

  async function onDrop(e: DragEvent) {
    e.preventDefault();
    isDragOver.value = false;
    const files = e.dataTransfer ? Array.from(e.dataTransfer.files) : [];
    if (files.length === 0) return;
    const before = snapshotIds();
    await assetStore.handleDroppedFiles(files);
    reportNew(before);
  }

  return { isDragOver, isScanning, importVideos, importFolder, onDragOver, onDragLeave, onDrop };
}
