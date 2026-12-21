'use strict';
/**
 * 九日AI剪辑 Electron 薄壳主进程。
 *
 * 职责边界（严格）：
 * - 解析数据根、拉起 guardian、等 READY、校验版本/构建/回环地址；
 * - 建一个隔离 session 的窗口，只加载 http://127.0.0.1:<port>/；
 * - 给顶层文档注入 bootstrap 头；拒绝一切其它导航/弹窗/权限/下载；
 * - 把窗口与原生能力经固定 IPC 暴露给前端；
 * - 退出时先 STOP 后端，再退进程。
 *
 * 不做业务、不读用户模型凭据、不把 secret 写进日志。
 */
const { app, BrowserWindow, dialog, ipcMain, Menu, net, nativeTheme, safeStorage, screen, session, shell } = require('electron');
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');

const { BackendClient } = require('./backend-client.cjs');
const { registerIpc } = require('./ipc.cjs');
const { resolveDataRoot } = require('./data-root.cjs');
const { createUpdater } = require('./updater.cjs');

const APP_ID = 'Jiuri.JiuriAIEdit.Desktop.2';
const STARTUP_TIMEOUT_MS = 30000;
const READY_TIMEOUT_MS = 45000;
/** 正常关闭总期限：STOP 回应与等待退出共享这 20 秒，不各等一次。 */
const SHUTDOWN_TOTAL_MS = 20000;
/** renderer 崩溃后的硬兜底期限。 */
const RENDERER_GONE_MS = 5000;
const HEADLESS = process.env.JIURI_SHELL_HEADLESS === '1';
const WINDOW_BACKGROUND = '#ffffff';
const NO_LEGACY = process.env.JIURI_NO_LEGACY === '1';
/** launcher 记录的启动模式；正常入口不会带 --no-sandbox。 */
const LAUNCH_MODE = process.env.JIURI_LAUNCH_MODE === 'compat' ? 'compat' : 'normal';

/**
 * 壳元数据：由 scripts/electron_shell_meta.cjs 从 backend/jiuri/version.py 生成。
 * main 里不再写第二个版本号/构建号字面量。
 */
const META_PATH = path.join(__dirname, 'build-meta.json');

function readBuildMeta() {
  const raw = fs.readFileSync(META_PATH, 'utf8');
  const meta = JSON.parse(raw);
  if (!meta || typeof meta.appVersion !== 'string' || !meta.appVersion
      || typeof meta.buildId !== 'string' || !meta.buildId) {
    throw new Error('build-meta.json 缺少 appVersion/buildId');
  }
  return meta;
}

let buildMeta = null;
let buildMetaError = '';
try {
  buildMeta = readBuildMeta();
} catch (err) {
  buildMetaError = `壳元数据不可用（${META_PATH}）：${err.message}。`
    + '请先运行 node scripts/electron_shell_meta.cjs';
}

// 数据根：一处决策（CLI > 环境变量 > portable 标记 > LOCALAPPDATA），
// 不按写权限漂移、不用临时目录兜底、不可写就报错退出。
const DATA_ROOT_DECISION = resolveDataRoot({
  argv: process.argv,
  env: process.env,
  launcherDir: process.env.JIURI_LAUNCHER_DIR || '',
  exeDir: path.dirname(app.getPath('exe')),
  appData: app.getPath('appData'),
});
const DATA_ROOT = DATA_ROOT_DECISION.root;
const DATA_ROOT_SOURCE = DATA_ROOT_DECISION.source;
const DATA_ROOT_ERROR = DATA_ROOT_DECISION.error;
const LOG_DIR = DATA_ROOT ? path.join(DATA_ROOT, 'logs') : '';
const LOG_PATH = LOG_DIR ? path.join(LOG_DIR, 'shell.log') : '';

function rotateLog() {
  if (!LOG_PATH) return;
  try {
    const stat = fs.statSync(LOG_PATH);
    if (stat.size > 2 * 1024 * 1024) fs.renameSync(LOG_PATH, LOG_PATH + '.1');
  } catch {
    /* 首次运行没有日志 */
  }
}

function log(message) {
  const line = `[${new Date().toISOString()}] ${message}\n`;
  if (LOG_PATH) {
    try {
      fs.appendFileSync(LOG_PATH, line, 'utf8');
    } catch {
      /* 日志失败不影响主流程 */
    }
  }
  if (!app.isPackaged) process.stderr.write(line);
}

if (DATA_ROOT_ERROR) {
  const detail = `${DATA_ROOT_ERROR}\n\n数据根来源：${DATA_ROOT_SOURCE || '(未确定)'}\n`
    + '可用 --data-dir=<目录> 或环境变量 JIURI_DATA_DIR 指定一个可写位置。';
  log('数据根不可用: ' + DATA_ROOT_ERROR);
  if (!HEADLESS) {
    try {
      dialog.showErrorBox('九日AI剪辑 启动失败', detail);
    } catch {
      /* 无 GUI 环境 */
    }
  }
  app.exit(1);
}

try {
  fs.mkdirSync(LOG_DIR, { recursive: true });
  rotateLog();
} catch {
  /* 数据根不可写时由上面的判定给出明确错误 */
}

const USER_DATA_DIR = path.join(DATA_ROOT, 'shell-profile');
try {
  // Chromium 的 process_singleton 要求 userData 目录已存在，否则锁文件创建失败（0x3），
  // requestSingleInstanceLock() 返回 false，进程会静默退出。
  fs.mkdirSync(USER_DATA_DIR, { recursive: true });
} catch (error) {
  // 某些 EDR 会拦 Electron 的 mkdir（EPERM/0x5），目录已存在时继续即可。
  if (!fs.existsSync(USER_DATA_DIR)) {
    log(`userData 目录创建失败: ${error.message}`);
    dialog.showErrorBox(
      '九日AI剪辑 启动失败',
      `无法创建数据目录：\n${USER_DATA_DIR}\n\n${error.message}\n\n请检查该目录的写入权限，或用 --data-dir 指定其它位置。`,
    );
    app.exit(1);
  }
  log(`userData 目录已存在，忽略 mkdir 失败: ${error.message}`);
}
app.setPath('userData', USER_DATA_DIR);

if (!app.requestSingleInstanceLock()) {
  log('已有实例持有单实例锁，本次启动退出');
  app.exit(0);
}

let win = null;
let client = null;
let shellSession = null;
let backendOrigin = '';
let legacyOrigin = '';
let bootstrapSecret = '';
let pageLoaded = false;
let rendererReady = false;
let windowShown = false;
let shuttingDown = false;
let startupFailed = false;
let startupTimer = null;
let updater = null;
let backendReady = null;
let upgradeHealthCommitted = false;
nativeTheme.themeSource = 'light';

/** 自动更新：优先自建 HTTPS 源（UPDATE_BASE_URL），未配置时回退 GitHub Releases（UPDATE_REPO）。 */
function initUpdater() {
  updater = createUpdater({
    currentVersion: buildMeta.appVersion,
    credentialStorage: safeStorage,
    baseUrl: buildMeta.updateBaseUrl || '',
    repo: buildMeta.updateRepo || '',
    dataRoot: DATA_ROOT,
    prepareUpgrade: async () => {
      if (!client || client.exited) throw new Error('后端未运行，无法准备升级备份');
      if (!backendReady) throw new Error('后端启动状态不可用');
      const response = await fetch(`${backendReady.baseUrl}/api/v1/upgrade/backup`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${backendReady.sessionToken}` },
        signal: AbortSignal.timeout(120000),
      });
      const result = await response.json().catch(() => ({}));
      if (!response.ok || !result.backup_id) {
        throw new Error(result.detail?.message || result.error?.message || `升级备份失败 HTTP ${response.status}`);
      }
      if (!/^[A-Za-z0-9_-]{1,80}$/.test(result.backup_id)) {
        throw new Error('升级备份编号格式非法');
      }
      const legacyRoot = app.isPackaged
        ? path.join(path.dirname(app.getPath('exe')), 'resources', 'backend', 'legacy')
        : path.resolve(__dirname, '..', '..', 'legacy');
      const configPath = path.join(legacyRoot, 'config.ini');
      if (fs.existsSync(configPath)) {
        const target = path.join(DATA_ROOT, 'upgrade-backups', result.backup_id, 'legacy-config.ini');
        fs.mkdirSync(path.dirname(target), { recursive: true });
        fs.copyFileSync(configPath, target);
        const hash = crypto.createHash('sha256').update(fs.readFileSync(target)).digest('hex');
        const manifestPath = path.join(DATA_ROOT, 'upgrade-backups', result.backup_id, 'manifest.json');
        const manifest = JSON.parse(fs.readFileSync(manifestPath, 'utf8'));
        manifest.files['legacy-config.ini'] = { size: fs.statSync(target).size, sha256: hash };
        fs.writeFileSync(manifestPath, JSON.stringify(manifest, null, 2));
        result.manifest_sha256 = crypto.createHash('sha256').update(fs.readFileSync(manifestPath)).digest('hex');
        result.legacy_config_path = configPath;
      }
      return result;
    },
    cancelUpgrade: async () => {
      if (!backendReady) return;
      const response = await fetch(`${backendReady.baseUrl}/api/v1/upgrade/cancel`, {
        method: 'POST', headers: { Authorization: `Bearer ${backendReady.sessionToken}` },
        signal: AbortSignal.timeout(30000),
      });
      if (!response.ok) throw new Error(`取消升级准备失败 HTTP ${response.status}`);
    },
    // 安装根目录：jiuri-shell.exe 与 launcher、unins000.exe 在同一层
    installDir: path.dirname(app.getPath('exe')),
    isPackaged: app.isPackaged,
    env: process.env,
    // 只有命令行 --data-dir 需要透传；环境变量会被安装器继承，便携标记跟着安装目录走
    relaunchDataDir: DATA_ROOT_SOURCE === 'cli' ? DATA_ROOT : '',
    // Electron 的 net.fetch 走系统代理（国内用户访问 GitHub 常要代理），Node 自带 fetch 不走
    fetchImpl: (url, init) => net.fetch(url, init),
    log,
  });
  updater.onChange((state) => {
    if (win && !win.isDestroyed()) win.webContents.send('jiuri:update-state', state);
  });
  updater.consumePendingResult();
}

/**
 * 升级成功后提交健康回执。只在渲染进程真正挂载、且恢复标记指向当前版本时提交；
 * 提交失败保留标记，下次启动按未通过健康检查回滚。
 */
async function commitUpgradeHealth() {
  if (upgradeHealthCommitted) return;
  const recovery = updater?.recoveryInfo();
  if (!recovery || recovery.targetVersion !== buildMeta.appVersion) return;
  let lastError = null;
  for (let attempt = 0; attempt < 3; attempt += 1) {
    try {
      const response = await fetch(`${backendOrigin}/api/v1/upgrade/healthy`, {
        method: 'POST', headers: { Authorization: `Bearer ${backendReady.sessionToken}` },
        signal: AbortSignal.timeout(10000),
      });
      if (!response.ok) throw new Error(`升级健康回执提交失败 HTTP ${response.status}`);
      upgradeHealthCommitted = true;
      log('[update] 升级健康回执已提交');
      return;
    } catch (error) {
      lastError = error;
      await new Promise((resolve) => setTimeout(resolve, 300 * (attempt + 1)));
    }
  }
  log(`[update] 升级健康回执未提交：${(lastError && lastError.message) || lastError}`);
}

/** 用户点「重启并更新」：先确认安装器真的起来了（它等本进程退出），再正常收尾。 */
async function installUpdateAndQuit() {
  await updater.launchInstaller();
  shutdown('update-install');
  return true;
}

function isSameOrigin(candidate, origin) {
  if (!origin) return false;
  try {
    return new URL(candidate).origin === origin;
  } catch {
    return false;
  }
}

function backendCommand() {
  const common = ['--parent-pid', String(process.pid), '--data-dir', DATA_ROOT];
  if (NO_LEGACY) common.push('--no-legacy');
  if (app.isPackaged) {
    const base = path.join(process.resourcesPath, 'backend');
    return { exe: path.join(base, 'jiuri-backend.exe'), args: common, cwd: base };
  }
  const desktopDir = path.join(__dirname, '..');
  const python = process.env.JIURI_PYTHON || 'python';
  return {
    exe: python,
    args: [path.join(desktopDir, 'electron_guardian.py'), ...common],
    cwd: path.join(desktopDir, '..'),
  };
}

function backendEnv() {
  const env = { ...process.env };
  delete env.ELECTRON_RUN_AS_NODE;
  delete env.PYTHONHOME;
  delete env.PYTHONPATH;
  delete env.VIRTUAL_ENV;
  env.JIURI_DATA_DIR = DATA_ROOT;
  env.PYTHONUTF8 = '1';
  env.PYTHONIOENCODING = 'utf-8';
  return env;
}

async function fetchJson(url, token) {
  const response = await fetch(url, {
    headers: { Authorization: `Bearer ${token}` },
    signal: AbortSignal.timeout(30000),
  });
  if (!response.ok) throw new Error(`健康检查失败 HTTP ${response.status}`);
  return response.json();
}

function maybeShow() {
  if (!win || win.isDestroyed() || !pageLoaded || !rendererReady) return;
  if (startupTimer) {
    clearTimeout(startupTimer);
    startupTimer = null;
  }
  if (windowShown) return;
  windowShown = true;
  win.show();
  win.focus();
  log('窗口已显示');
}

function failStartup(reason) {
  if (shuttingDown || startupFailed) return;
  startupFailed = true;
  log('启动失败: ' + reason);
  if (!HEADLESS) {
    try {
      dialog.showErrorBox('九日AI剪辑启动失败', `${reason}\n\n诊断日志：${LOG_PATH}`);
    } catch {
      /* 无 GUI 环境 */
    }
  }
  shutdown('startup-failed', 2);
}

/**
 * 硬兜底：期限一到直接结束进程，不再等待任何 STOP/管道。
 * 用于 renderer 崩溃（5s）与正常关闭（20s）两条路径。
 */
function armHardExit(deadlineMs, exitCode, label) {
  const timer = setTimeout(() => {
    log(`硬兜底到期（${label}）：强制结束`);
    try {
      if (client) client.kill();
    } catch {
      /* 已退出 */
    }
    app.exit(exitCode);
  }, Math.max(0, deadlineMs));
  if (typeof timer.unref === 'function') timer.unref();
  return timer;
}

/**
 * 收尾：一个总期限，STOP 回应与等待退出共享剩余时间。
 * @param {string} reason
 * @param {number} exitCode
 * @param {number} totalMs 本次收尾的总预算（正常 20s / renderer 崩溃 5s）
 */
async function shutdown(reason, exitCode = 0, totalMs = SHUTDOWN_TOTAL_MS) {
  if (shuttingDown) return;
  shuttingDown = true;
  const deadline = Date.now() + Math.max(0, totalMs);
  const remaining = () => Math.max(0, deadline - Date.now());
  log(`开始退出: ${reason}（预算 ${totalMs}ms）`);
  if (startupTimer) {
    clearTimeout(startupTimer);
    startupTimer = null;
  }
  const hardExit = armHardExit(remaining(), exitCode, reason);
  try {
    if (client) await client.stop(remaining());
  } catch (err) {
    log('停止后端异常: ' + err.message);
  }
  try {
    if (win && !win.isDestroyed()) win.destroy();
  } catch {
    /* 窗口已销毁 */
  }
  app.exit(exitCode);
}

function hardenSession() {
  shellSession = session.fromPartition('persist:jiuri-shell');
  shellSession.setPermissionRequestHandler((_contents, _permission, callback) => callback(false));
  shellSession.setPermissionCheckHandler(() => false);
  shellSession.on('will-download', (event) => {
    event.preventDefault();
    log('已阻止下载');
  });
  shellSession.webRequest.onBeforeSendHeaders((details, callback) => {
    const headers = details.requestHeaders;
    if (details.resourceType === 'mainFrame' && win && !win.isDestroyed()
        && details.webContentsId === win.webContents.id
        && isSameOrigin(details.url, backendOrigin)) {
      headers['X-Jiuri-Bootstrap'] = bootstrapSecret;
    }
    callback({ requestHeaders: headers });
  });
}

/**
 * 窗口尺寸按主屏可用区收敛：125%/150% 缩放的小屏上逻辑可用区可能小于 1024×640，
 * 固定最小尺寸会把窗口钳得比屏幕还大（内容区被裁）。最小尺寸取「设计下限」与可用区的较小值。
 */
const DESIGN_MIN = { width: 1024, height: 640 };
const DESIGN_DEFAULT = { width: 1440, height: 900 };

function fitWindowSize() {
  let area = null;
  try {
    area = screen.getPrimaryDisplay().workAreaSize;
  } catch {
    area = null;
  }
  if (!area || !(area.width > 0) || !(area.height > 0)) {
    return { ...DESIGN_DEFAULT, minWidth: DESIGN_MIN.width, minHeight: DESIGN_MIN.height };
  }
  const minWidth = Math.min(DESIGN_MIN.width, area.width);
  const minHeight = Math.min(DESIGN_MIN.height, area.height);
  return {
    width: Math.max(minWidth, Math.min(DESIGN_DEFAULT.width, area.width)),
    height: Math.max(minHeight, Math.min(DESIGN_DEFAULT.height, area.height)),
    minWidth,
    minHeight,
  };
}

function createWindow() {
  const size = fitWindowSize();
  log(`窗口尺寸 ${size.width}x${size.height} min=${size.minWidth}x${size.minHeight}`);
  win = new BrowserWindow({
    width: size.width,
    height: size.height,
    minWidth: size.minWidth,
    minHeight: size.minHeight,
    show: false,
    frame: false,
    backgroundColor: WINDOW_BACKGROUND,
    title: '九日AI剪辑',
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      session: shellSession,
      contextIsolation: true,
      sandbox: true,
      nodeIntegration: false,
      nodeIntegrationInWorker: false,
      webSecurity: true,
      allowRunningInsecureContent: false,
      webviewTag: false,
      spellcheck: false,
      devTools: !app.isPackaged,
    },
  });

  // 改分辨率/缩放或拔插显示器后重新收敛最小尺寸，避免窗口被钳在比屏幕还大的尺寸上。
  const refitMinimum = () => {
    if (!win || win.isDestroyed()) return;
    const next = fitWindowSize();
    win.setMinimumSize(next.minWidth, next.minHeight);
  };
  screen.on('display-metrics-changed', refitMinimum);
  screen.on('display-added', refitMinimum);
  screen.on('display-removed', refitMinimum);
  win.on('closed', () => {
    screen.removeListener('display-metrics-changed', refitMinimum);
    screen.removeListener('display-added', refitMinimum);
    screen.removeListener('display-removed', refitMinimum);
  });

  win.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
  win.webContents.on('will-attach-webview', (event) => event.preventDefault());

  // renderer 崩溃：只触发一次收尾，优先 STOP，故障发生起 5 秒内硬兜底。
  win.webContents.on('render-process-gone', (_event, details) => {
    const reason = (details && details.reason) || 'unknown';
    const exitCode = (details && details.exitCode) || 0;
    log(`renderer 崩溃: reason=${reason} exitCode=${exitCode}`);
    if (shuttingDown) return;
    shutdown(`renderer-gone:${reason}`, 3, RENDERER_GONE_MS);
  });

  win.webContents.on('will-navigate', (event, url) => {
    if (!isSameOrigin(url, backendOrigin)) {
      event.preventDefault();
      log('阻止顶层导航: ' + url);
    }
  });

  win.webContents.on('will-frame-navigate', (event) => {
    if (event.isMainFrame) return;
    const allowed = isSameOrigin(event.url, backendOrigin)
      || (legacyOrigin && isSameOrigin(event.url, legacyOrigin));
    if (!allowed) {
      event.preventDefault();
      log('阻止子 frame 导航: ' + event.url);
    }
  });

  win.webContents.on('did-finish-load', () => {
    pageLoaded = true;
    maybeShow();
  });

  win.on('close', (event) => {
    if (shuttingDown) return;
    event.preventDefault();
    shutdown('window-close');
  });

  win.on('closed', () => {
    win = null;
  });

  registerIpc({
    ipcMain,
    getWindow: () => win,
    isAppUrl: (url) => isSameOrigin(url, backendOrigin),
    dataRoot: DATA_ROOT,
    client,
    log,
    onRendererReady: async () => {
      rendererReady = true;
      maybeShow();
      void commitUpgradeHealth();
    },
    update: {
      state: () => updater.getState(),
      setGithubToken: (value) => updater.setGithubToken(value),
      check: () => updater.check({ manual: true }),
      install: () => installUpdateAndQuit(),
      openPage: async () => {
        if (!updater.pageUrl) throw new Error('没有发布页地址');
        await shell.openExternal(updater.pageUrl);
        return true;
      },
    },
  });

  return win;
}

async function boot() {
  nativeTheme.themeSource = 'light';
  Menu.setApplicationMenu(null);
  app.setAppUserModelId(APP_ID);
  if (!buildMeta) throw new Error(buildMetaError);
  initUpdater();
  log(`启动壳: version=${buildMeta.appVersion} build=${buildMeta.buildId} `
    + `mode=${LAUNCH_MODE} packaged=${app.isPackaged} dataSource=${DATA_ROOT_SOURCE} data=${DATA_ROOT}`);

  const command = backendCommand();
  client = new BackendClient({ ...command, env: backendEnv(), log });

  client.on('event', (message) => {
    if (message.event === 'EXIT' && !shuttingDown) {
      log('后端发出 EXIT: ' + JSON.stringify(message.error || {}));
      failStartup('后端进程已退出');
    }
  });
  client.on('exit', ({ code }) => {
    if (!shuttingDown) failStartup(`后端进程意外退出 (code=${code})`);
  });

  const secret = crypto.randomBytes(32).toString('hex');
  bootstrapSecret = crypto.randomBytes(32).toString('hex');

  const { ready } = await client.start({
    secret,
    bootstrapSecret,
    dataDir: DATA_ROOT,
    shellGate: true,
    legacyEnabled: !NO_LEGACY,
  }, { readyTimeout: READY_TIMEOUT_MS });
  backendReady = ready;

  const url = new URL(ready.baseUrl);
  if (url.protocol !== 'http:' || url.hostname !== '127.0.0.1' || !url.port
      || url.pathname !== '/' || url.search || url.hash) {
    throw new Error('后端地址不是合法回环地址: ' + ready.baseUrl);
  }
  backendOrigin = url.origin;
  legacyOrigin = ready.legacy && ready.legacy.baseUrl
    ? new URL(ready.legacy.baseUrl).origin : '';

  // 版本/构建绑定到壳元数据（派生自版本单源），不是只比较后端自己前后一致。
  if (ready.appVersion !== buildMeta.appVersion) {
    throw new Error(`READY 版本 ${ready.appVersion} 与壳元数据 ${buildMeta.appVersion} 不一致`);
  }
  if (ready.buildId !== buildMeta.buildId) {
    throw new Error(`READY 构建 ${ready.buildId} 与壳元数据 ${buildMeta.buildId} 不一致`);
  }

  const health = await fetchJson(`${backendOrigin}/api/v1/ready`, ready.sessionToken);
  if (!health || !health.app || health.app.version !== buildMeta.appVersion) {
    throw new Error('健康检查版本与壳元数据不一致');
  }
  const info = await client.request('APP_INFO', {}, 5000);
  if (info.buildId !== buildMeta.buildId || info.appVersion !== buildMeta.appVersion) {
    throw new Error('APP_INFO 版本/构建号与壳元数据不一致');
  }
  log(`后端就绪: version=${ready.appVersion} build=${ready.buildId} legacy=${ready.legacy.state}`);

  hardenSession();
  createWindow();
  updater.start();

  startupTimer = setTimeout(() => {
    if (!win || win.isDestroyed() || !win.isVisible()) {
      failStartup('前端 30s 内未完成 ready');
    }
  }, STARTUP_TIMEOUT_MS);

  await win.loadURL(backendOrigin + '/');
}

app.on('second-instance', () => {
  if (!win || win.isDestroyed()) return;
  if (win.isMinimized()) win.restore();
  win.focus();
});

app.on('window-all-closed', () => {
  if (!shuttingDown) shutdown('window-all-closed');
});

app.on('before-quit', (event) => {
  if (!shuttingDown) {
    event.preventDefault();
    shutdown('before-quit');
  }
});

app.on('will-quit', () => {
  if (client) client.kill();
});

process.on('uncaughtException', (err) => {
  log('未捕获异常: ' + (err && err.stack ? err.stack : String(err)));
  failStartup('主进程未捕获异常');
});

process.on('unhandledRejection', (reason) => {
  log('未处理 Promise: ' + String(reason));
});

app.whenReady().then(boot).catch((err) => {
  log('boot 失败: ' + (err && err.stack ? err.stack : String(err)));
  failStartup(err && err.message ? err.message : String(err));
});
