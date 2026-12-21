/**
 * 桌面桥能力封装接口 (对应公共通信契约 5.5)
 *
 * 两种宿主：Electron 薄壳（window.jiuriDesktop）与旧 pywebview（window.pywebview.api）。
 * 两者都没有时，服务层必须显式失败，不允许返回编造的本地路径。
 */
export type DesktopHostKind = 'electron' | 'pywebview' | 'none';

export interface IDesktopBridge {
  getHost(): DesktopHostKind;
  isAvailable(): boolean;
  checkReady(): boolean;
  onReadyChange(callback: (ready: boolean) => void): () => void;
  pickFiles(options?: { extensions?: string[] }): Promise<string[]>;
  pickDirectory(): Promise<string | null>;
  resolveDroppedFiles(files: File[]): Promise<string[]>;
  takeDroppedFiles(): Promise<string[]>;
  onNativeDrop(callback: (paths: string[]) => void): () => void;
  openPath(path: string): Promise<void>;
  minimize(): Promise<void>;
  toggleMaximize(): Promise<void>;
  close(): Promise<void>;
  dragWindow(): Promise<boolean>;
  notifyReady(): Promise<void>;
  getLegacyInfo(): Promise<any>;
  getLegacyInventory(): Promise<any>;
  restartLegacy(): Promise<any>;
}
