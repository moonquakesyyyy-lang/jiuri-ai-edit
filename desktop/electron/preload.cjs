'use strict';
/**
 * 预加载：唯一允许接触 File 对象的地方。
 *
 * - 真实 Explorer 拖放：在 preload 的捕获阶段拿 dataTransfer.files，
 *   立刻用 webUtils.getPathForFile 换成真实路径，再交给 main 做落盘/类型校验。
 * - 页面拿到的永远只是路径字符串，拿不到 File，也拿不到 Node。
 * - 合成 File（测试/网页内构造）没有本地路径，明确报错，不编造 D:\ 路径。
 */
const { contextBridge, ipcRenderer, webUtils } = require('electron');

const MAX_PENDING = 200;
const pendingDrops = [];
const dropListeners = new Set();

function pathsFromFileList(fileList) {
  const out = [];
  let list;
  try {
    list = Array.from(fileList || []);
  } catch {
    return out;
  }
  for (const file of list) {
    try {
      const filePath = webUtils.getPathForFile(file);
      if (typeof filePath === 'string' && filePath) out.push(filePath);
    } catch {
      /* 合成 File 没有本地路径：跳过，由上层给出明确错误 */
    }
  }
  return out;
}

function emitDrop(paths) {
  for (const listener of dropListeners) {
    try {
      listener(paths.slice());
    } catch {
      /* 页面回调异常不影响后续拖放 */
    }
  }
  try {
    window.dispatchEvent(new CustomEvent('jiuri-native-drop', { detail: { paths: paths.slice() } }));
  } catch {
    /* 事件派发失败不影响主通道 */
  }
}

async function acceptDrop(rawPaths) {
  if (!rawPaths.length) return [];
  const result = await ipcRenderer.invoke('jiuri:resolve-dropped', rawPaths);
  if (!result || !result.ok || !result.paths.length) return [];
  for (const p of result.paths) {
    if (pendingDrops.length < MAX_PENDING) pendingDrops.push(p);
  }
  emitDrop(result.paths);
  return result.paths;
}

window.addEventListener('dragover', (event) => {
  event.preventDefault();
}, true);

window.addEventListener('drop', (event) => {
  event.preventDefault();
  event.stopPropagation();
  const paths = pathsFromFileList(event.dataTransfer ? event.dataTransfer.files : []);
  acceptDrop(paths).catch(() => {});
}, true);

const api = {
  host: 'electron',
  protocol: 1,

  pickFiles: () => ipcRenderer.invoke('jiuri:pick-files'),
  pickDirectory: () => ipcRenderer.invoke('jiuri:pick-directory'),
  openPath: (target) => ipcRenderer.invoke('jiuri:open-path', target),
  copyText: (text) => ipcRenderer.invoke('jiuri:copy-text', text),
  showItemInFolder: (target) => ipcRenderer.invoke('jiuri:show-item-in-folder', target),

  minimize: () => ipcRenderer.invoke('jiuri:minimize'),
  toggleMaximize: () => ipcRenderer.invoke('jiuri:toggle-maximize'),
  close: () => ipcRenderer.invoke('jiuri:close'),

  appInfo: () => ipcRenderer.invoke('jiuri:app-info'),
  legacyInfo: () => ipcRenderer.invoke('jiuri:legacy-info'),
  legacyHealth: () => ipcRenderer.invoke('jiuri:legacy-health'),
  legacyInventory: () => ipcRenderer.invoke('jiuri:legacy-inventory'),
  legacyRestart: () => ipcRenderer.invoke('jiuri:legacy-restart'),

  async resolveDroppedFiles(files) {
    const paths = pathsFromFileList(files);
    if (!paths.length) {
      throw new Error('无法从拖放对象取得本地路径：请直接从资源管理器拖入文件');
    }
    const result = await ipcRenderer.invoke('jiuri:resolve-dropped', paths);
    if (!result || !result.ok) {
      throw new Error((result && result.error) || '拖放文件校验失败');
    }
    return result.paths;
  },

  takeDroppedFiles() {
    return pendingDrops.splice(0, pendingDrops.length);
  },

  onNativeDrop(callback) {
    if (typeof callback !== 'function') return () => {};
    dropListeners.add(callback);
    return () => dropListeners.delete(callback);
  },

  notifyReady: () => ipcRenderer.invoke('jiuri:renderer-ready'),

  updateState: () => ipcRenderer.invoke('jiuri:update-state'),
  setUpdateGithubToken: (value) => ipcRenderer.invoke('jiuri:update-github-token', value),
  checkForUpdate: () => ipcRenderer.invoke('jiuri:update-check'),
  installUpdate: () => ipcRenderer.invoke('jiuri:update-install'),
  openUpdatePage: () => ipcRenderer.invoke('jiuri:update-open-page'),
  onUpdateState(callback) {
    if (typeof callback !== 'function') return () => {};
    const listener = (_event, state) => {
      try { callback(state); } catch { /* 页面回调异常不影响主进程 */ }
    };
    ipcRenderer.on('jiuri:update-state', listener);
    return () => ipcRenderer.removeListener('jiuri:update-state', listener);
  },
};

contextBridge.exposeInMainWorld('jiuriDesktop', api);

function announceReady() {
  try {
    window.dispatchEvent(new Event('jiuri-desktop-ready'));
  } catch {
    /* 页面尚未就绪时忽略 */
  }
}

announceReady();
window.addEventListener('DOMContentLoaded', announceReady, { once: true });
