import { describe, it, expect, beforeEach, vi } from 'vitest';
import { desktopBridge } from '../services/desktop-bridge';
import type { JiuriDesktopBridge } from '../types/bootstrap';

function makeElectronBridge(overrides: Partial<JiuriDesktopBridge> = {}): JiuriDesktopBridge {
  return {
    host: 'electron',
    protocol: 1,
    pickFiles: vi.fn().mockResolvedValue(['D:\\media\\a.mp4']),
    pickDirectory: vi.fn().mockResolvedValue('D:\\out'),
    openPath: vi.fn().mockResolvedValue('D:\\out'),
    minimize: vi.fn().mockResolvedValue(true),
    toggleMaximize: vi.fn().mockResolvedValue(true),
    close: vi.fn().mockResolvedValue(true),
    appInfo: vi.fn().mockResolvedValue({ buildId: 'r16.electron.20261028' }),
    legacyInfo: vi.fn().mockResolvedValue({ ready: true }),
    legacyHealth: vi.fn().mockResolvedValue({ ready: true }),
    legacyInventory: vi.fn().mockResolvedValue({ modules: [] }),
    legacyRestart: vi.fn().mockResolvedValue({ ready: true }),
    resolveDroppedFiles: vi.fn().mockResolvedValue(['D:\\media\\drop.mp4']),
    takeDroppedFiles: vi.fn().mockReturnValue(['D:\\media\\queued.mp4']),
    onNativeDrop: vi.fn().mockReturnValue(() => {}),
    notifyReady: vi.fn().mockResolvedValue(true),
    ...overrides,
  };
}

describe('桌面桥能力与宿主选择', () => {
  beforeEach(() => {
    delete (window as any).__JIURI_BOOTSTRAP__;
    delete (window as any).pywebview;
    delete (window as any).jiuriDesktop;
  });

  it('无宿主时 isAvailable=false，host=none', () => {
    expect(desktopBridge.isAvailable()).toBe(false);
    expect(desktopBridge.getHost()).toBe('none');
  });

  it('Electron 注入后优先识别为 electron', () => {
    (window as any).jiuriDesktop = makeElectronBridge();
    (window as any).pywebview = { api: { pickFiles: async () => [] } };
    expect(desktopBridge.isAvailable()).toBe(true);
    expect(desktopBridge.getHost()).toBe('electron');
  });

  it('jiuri-desktop-ready 事件让 ready 状态响应式翻转', () => {
    const seen: boolean[] = [];
    const off = desktopBridge.onReadyChange((ready) => seen.push(ready));
    (window as any).jiuriDesktop = makeElectronBridge();
    window.dispatchEvent(new Event('jiuri-desktop-ready'));
    expect(seen).toEqual([false, true]);
    off();
  });

  it('无宿主时解析拖放必须显式失败，不返回编造路径', async () => {
    const file = new File(['x'], '测试视频.mp4', { type: 'video/mp4' });
    await expect(desktopBridge.resolveDroppedFiles([file])).rejects.toThrow(/桌面桥未就绪/);
  });

  it('无宿主时选择目录/文件必须显式失败', async () => {
    await expect(desktopBridge.pickDirectory()).rejects.toThrow(/桌面桥未就绪/);
    await expect(desktopBridge.pickFiles()).rejects.toThrow(/桌面桥未就绪/);
    await expect(desktopBridge.openPath('D:\\out')).rejects.toThrow(/桌面桥未就绪/);
  });

  it('Electron 宿主下所有本地能力都走 preload 桥', async () => {
    const bridge = makeElectronBridge();
    (window as any).jiuriDesktop = bridge;

    await expect(desktopBridge.pickFiles()).resolves.toEqual(['D:\\media\\a.mp4']);
    await expect(desktopBridge.pickDirectory()).resolves.toBe('D:\\out');
    await expect(desktopBridge.resolveDroppedFiles([])).resolves.toEqual(['D:\\media\\drop.mp4']);
    await expect(desktopBridge.takeDroppedFiles()).resolves.toEqual(['D:\\media\\queued.mp4']);
    await expect(desktopBridge.openPath('D:\\out')).resolves.toBeUndefined();
    await expect(desktopBridge.getLegacyInfo()).resolves.toEqual({ ready: true });
    await expect(desktopBridge.restartLegacy()).resolves.toEqual({ ready: true });
    await desktopBridge.notifyReady();

    expect(bridge.pickFiles).toHaveBeenCalled();
    expect(bridge.resolveDroppedFiles).toHaveBeenCalled();
    expect(bridge.notifyReady).toHaveBeenCalled();
  });

  it('Electron 宿主下 dragWindow 返回 false（交给 -webkit-app-region）', async () => {
    (window as any).jiuriDesktop = makeElectronBridge();
    await expect(desktopBridge.dragWindow()).resolves.toBe(false);
  });

  it('pywebview 宿主仍按 count 契约解析拖放', async () => {
    const resolve = vi.fn().mockResolvedValue(['D:\\drop.mp4']);
    (window as any).pywebview = { api: { resolveDroppedFiles: resolve } };
    const files = [new File(['x'], 'a.mp4'), new File(['y'], 'b.mp4')];
    await expect(desktopBridge.resolveDroppedFiles(files)).resolves.toEqual(['D:\\drop.mp4']);
    expect(resolve).toHaveBeenCalledWith(2);
  });

  it('onNativeDrop 在 Electron 宿主下订阅 preload 推送', () => {
    const bridge = makeElectronBridge();
    (window as any).jiuriDesktop = bridge;
    const cb = vi.fn();
    desktopBridge.onNativeDrop(cb);
    expect(bridge.onNativeDrop).toHaveBeenCalledWith(cb);
  });
});
