import type { DesktopHostKind, IDesktopBridge } from '../types/bridge';
import type { JiuriDesktopBridge, UpdateState } from '../types/bootstrap';

const NOT_READY_MESSAGE = '桌面桥未就绪：请从九日AI剪辑桌面应用启动，浏览器页面无法访问本地文件';

/** 取父目录：`C:\a\b.mp4` → `C:\a`，`C:\b.mp4` → `C:\`，`/a/b.mp4` → `/a`。 */
export function parentDirOf(path: string): string {
  const trimmed = path.replace(/[\\/]+$/, '');
  const index = Math.max(trimmed.lastIndexOf('/'), trimmed.lastIndexOf('\\'));
  if (index < 0) return '';
  if (index === 0) return trimmed.slice(0, 1);
  if (index === 2 && /^[A-Za-z]:[\\/]/.test(trimmed)) return trimmed.slice(0, 3);
  return trimmed.slice(0, index);
}

/**
 * 桌面桥服务。
 *
 * 宿主优先级：Electron 薄壳（window.jiuriDesktop）> 旧 pywebview（window.pywebview.api）> 无。
 * 无宿主时所有需要本地能力的调用都显式抛错，绝不返回 `D:\素材\xxx` 这类编造路径。
 */
export class DesktopBridgeService implements IDesktopBridge {
  private static instance: DesktopBridgeService;
  private readyListeners: Array<(ready: boolean) => void> = [];
  private currentReady = false;

  constructor() {
    this.currentReady = this.isAvailable();
    if (typeof window !== 'undefined') {
      window.addEventListener('jiuri-desktop-ready', () => {
        this.updateReady(this.isAvailable());
      });
      window.addEventListener('pywebviewready', () => {
        this.updateReady(this.isAvailable());
      });

      // 启动短期探测（解决宿主对象注入与事件时序差异）
      let count = 0;
      const timer = setInterval(() => {
        count++;
        if (typeof window === 'undefined') {
          clearInterval(timer);
          return;
        }
        if (this.isAvailable()) {
          this.updateReady(true);
          clearInterval(timer);
        } else if (count > 25) {
          clearInterval(timer);
        }
      }, 120);
    }
  }

  public static getInstance(): DesktopBridgeService {
    if (!DesktopBridgeService.instance) {
      DesktopBridgeService.instance = new DesktopBridgeService();
    }
    return DesktopBridgeService.instance;
  }

  public getHost(): DesktopHostKind {
    if (typeof window === 'undefined') return 'none';
    if (window.jiuriDesktop && window.jiuriDesktop.host === 'electron') return 'electron';
    if (window.pywebview?.api) return 'pywebview';
    return 'none';
  }

  public getElectronBridge(): JiuriDesktopBridge | null {
    if (typeof window === 'undefined') return null;
    return window.jiuriDesktop?.host === 'electron' ? window.jiuriDesktop : null;
  }

  public getRawBridge() {
    if (typeof window === 'undefined') return null;
    return window.pywebview?.api ?? null;
  }

  public isAvailable(): boolean {
    return this.getHost() !== 'none';
  }

  public checkReady(): boolean {
    const ready = this.isAvailable();
    if (ready !== this.currentReady) {
      this.updateReady(ready);
    }
    return ready;
  }

  public onReadyChange(callback: (ready: boolean) => void): () => void {
    this.readyListeners.push(callback);
    callback(this.checkReady());
    return () => {
      this.readyListeners = this.readyListeners.filter((cb) => cb !== callback);
    };
  }

  private updateReady(ready: boolean) {
    if (this.currentReady === ready) return;
    this.currentReady = ready;
    this.readyListeners.forEach((cb) => {
      try {
        cb(ready);
      } catch (err) {
        console.error('[DesktopBridge] ready 监听回调执行异常:', err);
      }
    });
  }

  private requireHost(): DesktopHostKind {
    const host = this.getHost();
    if (host === 'none') throw new Error(NOT_READY_MESSAGE);
    return host;
  }

  // 1. 选择本地视频文件
  public async pickFiles(options?: { extensions?: string[] }): Promise<string[]> {
    const host = this.requireHost();
    if (host === 'electron') {
      return await this.getElectronBridge()!.pickFiles();
    }
    const bridge = this.getRawBridge();
    if (!bridge?.pickFiles) throw new Error(NOT_READY_MESSAGE);
    void options;
    return await bridge.pickFiles();
  }

  // 2. 选择目录
  public async pickDirectory(): Promise<string | null> {
    const host = this.requireHost();
    if (host === 'electron') {
      return await this.getElectronBridge()!.pickDirectory();
    }
    const bridge = this.getRawBridge();
    if (!bridge?.pickDirectory) throw new Error(NOT_READY_MESSAGE);
    return await bridge.pickDirectory();
  }

  // 3. 原生拖放解析：Electron 只接受真实 File（preload 里换路径），合成 File 明确失败
  public async resolveDroppedFiles(files: File[]): Promise<string[]> {
    const host = this.requireHost();
    if (host === 'electron') {
      return await this.getElectronBridge()!.resolveDroppedFiles(files);
    }
    const bridge = this.getRawBridge();
    if (!bridge?.resolveDroppedFiles) throw new Error(NOT_READY_MESSAGE);
    return await bridge.resolveDroppedFiles(files.length);
  }

  // 4. 打开目录或成片
  public async openPath(path: string): Promise<void> {
    const host = this.requireHost();
    if (host === 'electron') {
      await this.getElectronBridge()!.openPath(path);
      return;
    }
    const bridge = this.getRawBridge();
    if (!bridge?.openPath) throw new Error(NOT_READY_MESSAGE);
    await bridge.openPath(path);
  }

  /**
   * 4b. 「打开目录」专用：传入成片文件路径，打开它所在的文件夹（Electron 下同时选中该文件）。
   * openPath 收到文件路径会用默认播放器打开视频，所以这里不能直接转交 openPath。
   * 旧 preload 没有 showItemInFolder 时回落成打开父目录。
   */
  public async revealInFolder(filePath: string): Promise<void> {
    const host = this.requireHost();
    if (host === 'electron') {
      const bridge = this.getElectronBridge()!;
      if (typeof bridge.showItemInFolder === 'function') {
        await bridge.showItemInFolder(filePath);
        return;
      }
    }
    await this.openPath(parentDirOf(filePath) || filePath);
  }

  // 5. 窗口最小化
  public async minimize(): Promise<void> {
    const host = this.getHost();
    if (host === 'electron') {
      await this.getElectronBridge()!.minimize();
      return;
    }
    await this.getRawBridge()?.minimize?.();
  }

  // 6. 窗口最大化/还原
  public async toggleMaximize(): Promise<void> {
    const host = this.getHost();
    if (host === 'electron') {
      await this.getElectronBridge()!.toggleMaximize();
      return;
    }
    await this.getRawBridge()?.toggleMaximize?.();
  }

  // 7. 关闭窗口
  public async close(): Promise<void> {
    const host = this.getHost();
    if (host === 'electron') {
      await this.getElectronBridge()!.close();
      return;
    }
    const bridge = this.getRawBridge();
    if (bridge?.close) {
      await bridge.close();
      return;
    }
    window.close();
  }

  // 8. 原生 Windows 顶栏拖动：只有 pywebview 需要；Electron 用 -webkit-app-region
  public async dragWindow(): Promise<boolean> {
    const bridge = this.getRawBridge();
    if (this.getHost() === 'pywebview' && bridge?.dragWindow) {
      return await bridge.dragWindow();
    }
    return false;
  }

  // 9. 主动拉取宿主原生拖放队列文件路径
  public async takeDroppedFiles(): Promise<string[]> {
    const host = this.getHost();
    if (host === 'electron') {
      return this.getElectronBridge()!.takeDroppedFiles();
    }
    const bridge = this.getRawBridge();
    if (bridge?.takeDroppedFiles) {
      return await bridge.takeDroppedFiles();
    }
    return [];
  }

  // 10. 原生拖放推送（Electron preload 捕获真实路径后回调；pywebview 走全局回调）
  public onNativeDrop(callback: (paths: string[]) => void): () => void {
    const host = this.getHost();
    if (host === 'electron') {
      return this.getElectronBridge()!.onNativeDrop(callback);
    }
    return () => {};
  }

  // 11. 通知宿主前端已就绪（Electron 主进程据此显示窗口）
  public async notifyReady(): Promise<void> {
    const host = this.getHost();
    if (host === 'electron') {
      await this.getElectronBridge()!.notifyReady();
    }
  }

  // 12. 原版兼容服务桥接能力 (legacyInfo / legacyHealth / legacyRestart)
  public async getLegacyInfo(): Promise<any> {
    const host = this.getHost();
    if (host === 'electron') {
      return await this.getElectronBridge()!.legacyInfo();
    }
    const bridge = this.getRawBridge();
    if (bridge?.legacyInfo) return await bridge.legacyInfo();
    if (bridge?.legacyHealth) return await bridge.legacyHealth();
    return null;
  }

  // 13. 自动更新（只有 Electron 壳有；老 preload 或浏览器里返回 null / 空操作）
  private updateApi() {
    return this.getHost() === 'electron' ? this.getElectronBridge() : null;
  }

  public async getUpdateState(): Promise<UpdateState | null> {
    const api = this.updateApi();
    return api?.updateState ? await api.updateState() : null;
  }

  public async setUpdateGithubToken(value: string): Promise<UpdateState> {
    const api = this.updateApi();
    if (!api?.setUpdateGithubToken) throw new Error('当前桌面版本不支持在页面保存更新令牌，请先升级桌面程序');
    return await api.setUpdateGithubToken(value);
  }

  public async checkForUpdate(): Promise<UpdateState | null> {
    const api = this.updateApi();
    return api?.checkForUpdate ? await api.checkForUpdate() : null;
  }

  public async installUpdate(): Promise<void> {
    const api = this.updateApi();
    if (!api?.installUpdate) throw new Error('当前版本不支持自动更新');
    await api.installUpdate();
  }

  public async openUpdatePage(): Promise<void> {
    const api = this.updateApi();
    if (!api?.openUpdatePage) throw new Error('当前版本不支持打开发布页');
    await api.openUpdatePage();
  }

  public onUpdateState(callback: (state: UpdateState) => void): () => void {
    const api = this.updateApi();
    return api?.onUpdateState ? api.onUpdateState(callback) : () => {};
  }

  public async getLegacyInventory(): Promise<any> {
    const host = this.getHost();
    if (host === 'electron') {
      return await this.getElectronBridge()!.legacyInventory();
    }
    const bridge = this.getRawBridge();
    if (bridge?.legacyInventory) return await bridge.legacyInventory();
    return null;
  }

  public async restartLegacy(): Promise<any> {
    const host = this.getHost();
    if (host === 'electron') {
      return await this.getElectronBridge()!.legacyRestart();
    }
    const bridge = this.getRawBridge();
    if (bridge?.legacyRestart) return await bridge.legacyRestart();
    return null;
  }
}

export const desktopBridge = DesktopBridgeService.getInstance();
