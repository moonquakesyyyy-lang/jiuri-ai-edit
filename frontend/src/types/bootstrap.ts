/**
 * 启动信息与通信配置 (严格对齐 docs/frontend-integration.md)
 */
export interface AppBootstrap {
  apiBaseUrl: string; // 运行时求值，动态端口，如 window.location.origin
  sessionToken: string;
  appVersion: string;
  /** 构建标识（如 r15.20261027）：由 backend/jiuri/version.py 的 BUILD_ID 注入 */
  buildId?: string;
  desktop: boolean;
  frontendMode?: 'dist' | 'fallback' | 'dev';
  /**
   * 这份文档的 CSP 实际放行的额外 frame 源（精确 origin，无通配）。
   * 旧工作台换端口后当前文档不会自动放宽，视图据此提示「需刷新」。
   */
  frameOrigins?: string[];
}

export interface PywebviewDropStatus {
  installed: boolean;
  webviewExternalDropDisabled: boolean;
  error: string;
  pending: number;
}

/** Electron 薄壳经 preload 暴露的最小能力面（只有路径，没有 File，没有 Node）。 */
export interface JiuriDesktopBridge {
  host: 'electron';
  protocol: number;
  pickFiles: () => Promise<string[]>;
  pickDirectory: () => Promise<string | null>;
  openPath: (target: string) => Promise<string>;
  copyText?: (text: string) => Promise<boolean>;
  /** 打开文件所在文件夹并选中该文件；旧安装包的 preload 没有这个方法 */
  showItemInFolder?: (target: string) => Promise<string>;
  minimize: () => Promise<boolean>;
  toggleMaximize: () => Promise<boolean>;
  close: () => Promise<boolean>;
  appInfo: () => Promise<any>;
  legacyInfo: () => Promise<any>;
  legacyHealth: () => Promise<any>;
  legacyInventory: () => Promise<any>;
  legacyRestart: () => Promise<any>;
  resolveDroppedFiles: (files: File[]) => Promise<string[]>;
  takeDroppedFiles: () => string[];
  onNativeDrop: (callback: (paths: string[]) => void) => () => void;
  notifyReady: () => Promise<boolean>;
  /** 自动更新（2.2.4 起）；更老的 preload 没有这些方法 */
  updateState?: () => Promise<UpdateState>;
  setUpdateGithubToken?: (value: string) => Promise<UpdateState>;
  checkForUpdate?: () => Promise<UpdateState>;
  installUpdate?: () => Promise<boolean>;
  openUpdatePage?: () => Promise<boolean>;
  onUpdateState?: (callback: (state: UpdateState) => void) => () => void;
}

export type UpdateStatus =
  | 'disabled' | 'idle' | 'checking' | 'up-to-date' | 'available'
  | 'downloading' | 'ready' | 'installing' | 'error';

/** 主进程 updater.cjs 的状态快照 */
export interface UpdateState {
  status: UpdateStatus;
  current: string;
  source: string;
  /** 是否需要 GitHub 令牌（自建 HTTPS 更新源为 false） */
  requiresToken?: boolean;
  /** 是安装包装的、能静默覆盖安装 */
  canInstall: boolean;
  pageAvailable: boolean;
  tokenConfigured?: boolean;
  tokenStorageAvailable?: boolean;
  tokenMessage?: string;
  latest: { version: string; buildId: string; notes: string; size: number; publishedAt: string } | null;
  received: number;
  total: number;
  message: string;
  checkedAt: number;
  lastResult: { ok: boolean; from: string; to: string; message: string } | null;
}

declare global {
  interface Window {
    __JIURI_BOOTSTRAP__?: AppBootstrap;
    __JIURI_NATIVE_DROP__?: (paths: string[]) => void;
    jiuriDesktop?: JiuriDesktopBridge;
    pywebview?: {
      api?: {
        pickFiles?: () => Promise<string[]>;
        pickDirectory?: () => Promise<string | null>;
        resolveDroppedFiles?: (count: number) => Promise<string[]>;
        takeDroppedFiles?: () => Promise<string[]>;
        openPath?: (path: string) => Promise<boolean>;
        minimize?: () => Promise<boolean>;
        toggleMaximize?: () => Promise<boolean>;
        close?: () => Promise<boolean>;
        dragWindow?: () => Promise<boolean>;
        installNativeDrop?: () => Promise<boolean>;
        dropStatus?: () => Promise<PywebviewDropStatus>;
        appInfo?: () => Promise<any>;
        legacyHealth?: () => Promise<any>;
        legacyInfo?: () => Promise<any>;
        legacyInventory?: () => Promise<any>;
        legacyRestart?: () => Promise<any>;
      };
    };
  }
}
