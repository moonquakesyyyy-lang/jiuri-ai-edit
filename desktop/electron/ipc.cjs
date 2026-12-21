'use strict';
/**
 * 主进程 IPC：所有 renderer → main 的能力都从这里过。
 *
 * 三条硬规则：
 * 1. 只接受主窗口主 frame 的调用（sender / senderFrame / URL 三重校验）；
 * 2. 路径必须来自真实对话框、真实拖放或用户显式输入，且落盘校验后才交给 shell；
 * 3. 不把 File 对象、不把任意 URL、不把可执行文件交给系统。
 */
const fs = require('node:fs');
const path = require('node:path');
const { dialog, shell, clipboard } = require('electron');

const VIDEO_EXT = new Set([
  '.mp4', '.mov', '.mkv', '.avi', '.m4v', '.webm', '.flv', '.wmv',
  '.ts', '.m2ts', '.mpg', '.mpeg', '.3gp', '.ogv',
]);
const AUDIO_EXT = new Set(['.mp3', '.wav', '.m4a', '.aac', '.flac', '.ogg', '.wma', '.opus']);
const IMAGE_EXT = new Set(['.jpg', '.jpeg', '.png', '.webp', '.gif', '.bmp', '.tif', '.tiff']);
const DOC_EXT = new Set(['.txt', '.md', '.json', '.csv', '.log', '.srt', '.ass', '.vtt', '.pdf']);
const BLOCKED_EXT = new Set([
  '.exe', '.bat', '.cmd', '.ps1', '.psm1', '.vbs', '.vbe', '.js', '.jse', '.wsf', '.wsh',
  '.msi', '.msp', '.scr', '.com', '.pif', '.dll', '.sys', '.lnk', '.reg', '.hta', '.cpl',
  '.jar', '.py', '.pyw', '.sh', '.bash', '.msc', '.scf', '.inf', '.url', '.application',
  '.gadget', '.msh', '.msh1', '.msh2', '.settingcontent-ms', '.search-ms',
]);

const MEDIA_EXT = new Set([...VIDEO_EXT, ...AUDIO_EXT, ...IMAGE_EXT]);
const OPENABLE_EXT = new Set([...MEDIA_EXT, ...DOC_EXT]);

function isPlainAbsolute(p) {
  if (typeof p !== 'string' || !p || p.includes('\0')) return false;
  const isDrivePath = /^[a-z]:[\\/]/i.test(p);
  if (!isDrivePath && /^[a-z][a-z0-9+.-]*:/i.test(p)) return false; // file: / http: / ms-msdt: ...
  if (p.startsWith('\\\\') || p.startsWith('//')) return false; // UNC / 设备路径
  return path.isAbsolute(p);
}

function resolveExisting(p) {
  const real = fs.realpathSync.native(p);
  const stat = fs.statSync(real);
  return { real, stat };
}

function assertOpenable(rawPath, dataRoot, { mediaOnly = false } = {}) {
  if (rawPath === '') return dataRoot;
  if (!isPlainAbsolute(rawPath)) throw new Error('路径必须是本地绝对路径');
  const { real, stat } = resolveExisting(rawPath);
  if (stat.isDirectory()) return real;
  if (!stat.isFile()) throw new Error('只允许普通文件或目录');
  const ext = path.extname(real).toLowerCase();
  if (BLOCKED_EXT.has(ext)) throw new Error('拒绝打开可执行/脚本类型文件');
  const allowed = mediaOnly ? MEDIA_EXT : OPENABLE_EXT;
  if (!allowed.has(ext)) throw new Error('不支持的文件类型: ' + (ext || '(无扩展名)'));
  return real;
}

function registerIpc({ ipcMain, getWindow, isAppUrl, dataRoot, client, log = () => {},
                       onRendererReady = () => {}, update = null }) {
  const assertSender = (event) => {
    const win = getWindow();
    if (!win || win.isDestroyed()) throw new Error('主窗口不存在');
    if (event.sender !== win.webContents) throw new Error('IPC 来源不是主窗口');
    const frame = event.senderFrame;
    if (!frame || frame !== win.webContents.mainFrame) {
      throw new Error('IPC 只接受主 frame');
    }
    if (!isAppUrl(frame.url || '')) throw new Error('IPC 来源不是应用页面');
    return win;
  };

  const handle = (channel, fn) => {
    ipcMain.handle(channel, async (event, ...args) => {
      const win = assertSender(event);
      return fn(win, ...args);
    });
  };

  handle('jiuri:pick-files', async (win) => {
    const result = await dialog.showOpenDialog(win, {
      title: '选择视频素材',
      properties: ['openFile', 'multiSelections'],
      filters: [
        { name: '视频文件', extensions: [...VIDEO_EXT].map((e) => e.slice(1)) },
        { name: '全部文件', extensions: ['*'] },
      ],
    });
    if (result.canceled) return [];
    return result.filePaths.filter((p) => {
      try {
        assertOpenable(p, dataRoot, { mediaOnly: true });
        return true;
      } catch (err) {
        log('[ipc] 忽略不可用文件: ' + err.message);
        return false;
      }
    });
  });

  handle('jiuri:pick-directory', async (win) => {
    const result = await dialog.showOpenDialog(win, {
      title: '选择输出目录',
      properties: ['openDirectory', 'createDirectory'],
    });
    if (result.canceled || !result.filePaths.length) return null;
    return assertOpenable(result.filePaths[0], dataRoot);
  });

  handle('jiuri:open-path', async (_win, target) => {
    const resolved = assertOpenable(target, dataRoot);
    const error = await shell.openPath(resolved);
    if (error) throw new Error('系统无法打开该路径: ' + error);
    return resolved;
  });

  handle('jiuri:copy-text', async (_win, text) => {
    if (typeof text !== 'string' || text.length > 10000) throw new Error('复制内容超过长度限制');
    clipboard.writeText(text);
    return true;
  });

  // 「打开目录」：文件 → 在资源管理器里打开所在文件夹并选中它；目录 → 直接打开
  handle('jiuri:show-item-in-folder', async (_win, target) => {
    const resolved = assertOpenable(target, dataRoot);
    if (fs.statSync(resolved).isDirectory()) {
      const error = await shell.openPath(resolved);
      if (error) throw new Error('系统无法打开该路径: ' + error);
    } else {
      shell.showItemInFolder(resolved);
    }
    return resolved;
  });

  handle('jiuri:minimize', async (win) => {
    win.minimize();
    return true;
  });

  handle('jiuri:toggle-maximize', async (win) => {
    if (win.isMaximized()) win.unmaximize();
    else win.maximize();
    return win.isMaximized();
  });

  handle('jiuri:close', async (win) => {
    win.close();
    return true;
  });

  handle('jiuri:resolve-dropped', async (_win, paths) => {
    if (!Array.isArray(paths)) return { ok: false, error: '拖放参数必须是路径数组' };
    const accepted = [];
    const rejected = [];
    for (const candidate of paths.slice(0, 200)) {
      try {
        accepted.push(assertOpenable(candidate, dataRoot, { mediaOnly: true }));
      } catch (err) {
        rejected.push({ path: String(candidate).slice(0, 260), reason: err.message });
      }
    }
    if (!accepted.length) {
      return { ok: false, error: rejected[0]?.reason || '没有可用的本地媒体文件', rejected };
    }
    return { ok: true, paths: accepted, rejected };
  });

  handle('jiuri:renderer-ready', async () => {
    await onRendererReady();
    return true;
  });

  handle('jiuri:app-info', async () => client.request('APP_INFO', {}, 5000));
  handle('jiuri:legacy-info', async () => client.request('LEGACY_INFO', {}, 5000));
  handle('jiuri:legacy-health', async () => client.request('LEGACY_HEALTH', {}, 5000));
  handle('jiuri:legacy-inventory', async () => client.request('LEGACY_INVENTORY', {}, 95000));
  handle('jiuri:legacy-restart', async () => client.request('LEGACY_RESTART', {}, 95000));

  // 自动更新：页面只能查状态、触发检查、确认安装、打开固定的发布页；拿不到任何路径或 URL 参数
  if (update) {
    handle('jiuri:update-state', async () => update.state());
    handle('jiuri:update-github-token', async (_win, value) => update.setGithubToken(value));
    handle('jiuri:update-check', async () => update.check());
    handle('jiuri:update-install', async () => update.install());
    handle('jiuri:update-open-page', async () => update.openPage());
  }

  return { assertOpenable };
}

module.exports = {
  registerIpc, assertOpenable, isPlainAbsolute,
  VIDEO_EXT, AUDIO_EXT, IMAGE_EXT, DOC_EXT, BLOCKED_EXT, MEDIA_EXT, OPENABLE_EXT,
};
