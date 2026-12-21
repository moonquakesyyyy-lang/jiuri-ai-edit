'use strict';
/**
 * P4：Electron 薄壳 GUI 验收（Playwright _electron）。
 *
 * 只做「用户真能看到/点到」的检查：窗口可见、页面非白屏、bootstrap 注入、
 * 桌面桥可用、CSP 生效、外链/弹窗被拦、合成拖放不产生假路径、退出后端口释放。
 *
 * 退出码：0 全过；1 断言失败；2 环境冲突；3 工具/启动受阻（BLOCKED）。
 */
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');

const ROOT = path.resolve(__dirname, '..');
const SHELL_DIR = path.join(ROOT, 'desktop', 'electron');
const RUN_ID = process.env.JIURI_RUN_ID || 'manual';
// 证据根目录可覆盖：整改验收要落在 electron-remediation 下，不能写回旧目录
const EVIDENCE = process.env.JIURI_EVIDENCE_DIR
  ? path.resolve(process.env.JIURI_EVIDENCE_DIR)
  : path.join(ROOT, 'docs', 'evidence', 'electron-shell', RUN_ID);
const DATA_DIR = path.join(ROOT, '.pytest-tmp-electron-gui', RUN_ID);
const LOG_PATH = path.join(EVIDENCE, 'p4-gui.log');
// 安装后冒烟与候选验收都跑 compat，表名必须能分开，否则后跑的会覆盖先跑的
const TABLE_SUFFIX = process.env.JIURI_TABLE_SUFFIX || '';

const checks = [];
let currentPhase = '启动及页面初始化';
const consoleLines = [];

function log(line) {
  const text = `[${new Date().toISOString()}] ${line}`;
  consoleLines.push(text);
  process.stdout.write(text + '\n');
}

function record(name, ok, detail) {
  checks.push({ name, ok: Boolean(ok), detail: String(detail || '') });
  log(`${ok ? 'PASS' : 'FAIL'} ${name} :: ${detail || ''}`);
}

async function check(name, fn) {
  const previousPhase = currentPhase;
  currentPhase = name;
  try {
    const detail = await fn();
    record(name, true, detail);
    return true;
  } catch (err) {
    record(name, false, err && err.message ? err.message : String(err));
    return false;
  } finally {
    currentPhase = previousPhase;
  }
}

function assert(condition, message) {
  if (!condition) throw new Error(message);
}

// 结果表落盘必须只有一条路径：正常结束、启动失败、进程级异常都走它。
// Playwright 的 driver 会在后台任务里抛 "Process failed to launch!"，
// 那是 unhandledRejection，不会进 await 的 catch——所以必须有进程级兜底。
function writeTable(extra = {}) {
  const failed = checks.filter((item) => !item.ok).length;
  const mode = extra.mode || currentMode();
  const summary = {
    runId: RUN_ID,
    startedAt: new Date().toISOString(),
    mode,
    compat: mode === 'compat',
    appExe: process.env.JIURI_APP_EXE || '',
    checks,
    passed: checks.length - failed,
    failed,
    pageErrors: extra.pageErrors || [],
    consoleErrors: extra.consoleErrors || 0,
    ...extra,
  };
  fs.writeFileSync(path.join(EVIDENCE, `p4-gui-${mode}${TABLE_SUFFIX}.json`),
    JSON.stringify(summary, null, 2), 'utf8');
  fs.writeFileSync(LOG_PATH, consoleLines.join('\n') + '\n', 'utf8');
  log(`SUMMARY pass=${summary.passed} fail=${summary.failed} mode=${mode}`
    + (summary.envConflict ? ' envConflict=true' : ''));
  return summary;
}

function currentMode() {
  if (!process.env.JIURI_APP_EXE) return 'dev';
  return process.env.JIURI_COMPAT_MODE === '1' ? 'compat' : 'normal';
}

/**
 * 已知环境签名：只有这些模式才允许自称「可能是环境因素」。
 * 即便如此，门禁还要用同一 exe 的 A/B 对照（默认 vs --no-sandbox）才认。
 */
const ENV_SIGNATURES = [
  { code: 'E_ENV_CHROMIUM_SANDBOX', pattern: /(process failed to launch|failed to launch|chrome[-_ ]?sandbox|--no-sandbox)/i },
  { code: 'E_ENV_CRASHPAD', pattern: /crashpad/i },
  { code: 'E_ENV_GPU_PROCESS', pattern: /(gpu process|gpu_init|gpu initialization)/i },
  { code: 'E_ENV_DISPLAY', pattern: /(no display|cannot open display|session 0|interactive desktop)/i },
];

function classifyLaunchError(message) {
  const text = String(message || '');
  for (const item of ENV_SIGNATURES) {
    if (item.pattern.test(text)) return item.code;
  }
  return '';
}

function envAllowList() {
  const keys = ['ELECTRON_RUN_AS_NODE', 'NODE_OPTIONS', 'NODE_PATH',
    'ELECTRON_DISABLE_CRASH_REPORTER', 'JIURI_COMPAT_MODE',
    'JIURI_SHELL_HEADLESS', 'JIURI_EXPECT_LEGACY'];
  const out = {};
  for (const key of keys) out[key] = process.env[key] ?? null;
  return out;
}

/**
 * 直接 spawn 目标 exe，抓真实退出码与 stderr。
 *
 * Playwright 启动失败时只给一句 "Process failed to launch!"，子进程 stderr 被吞掉；
 * 没有真实 stderr 就没法区分「产品起不来」和「本机环境不让起」。这个探针只取证据，
 * 不参与任何产品断言，也不往 argv 里塞 --no-sandbox（A/B 由门禁脚本用同一 exe 做）。
 */
function spawnProbe(exe, args, mode, observeMs = 10000) {
  return new Promise((resolve) => {
    if (!exe || !fs.existsSync(exe)) {
      resolve({ skipped: true, reason: 'no-exe' });
      return;
    }
    const { spawn } = require('node:child_process');
    // 必须保留 --data-dir：缺它 main.cjs 会自己退出，探针就变成「参数错」而不是「起不来」。
    const probeArgs = args.slice();
    let stderr = '';
    let settled = false;
    let exited = false;
    let exitCode = null;
    const child = spawn(exe, probeArgs, {
      cwd: path.dirname(exe),
      env: { ...process.env, JIURI_SPAWN_PROBE: '1' },
      stdio: ['ignore', 'ignore', 'pipe'],
      windowsHide: true,
    });
    const finish = (extra) => {
      if (settled) return;
      settled = true;
      try { if (!exited) child.kill(); } catch { /* 已退出 */ }
      resolve({
        mode,
        argv: [exe, ...probeArgs],
        cwd: path.dirname(exe),
        exited,
        exitCode,
        observedMs: observeMs,
        stderrTail: stderr.slice(-4000),
        ...extra,
      });
    };
    child.stderr.on('data', (chunk) => { stderr += chunk.toString(); });
    child.on('error', (err) => finish({ spawnError: err.message }));
    child.on('exit', (code) => { exited = true; exitCode = code; finish({}); });
    setTimeout(() => finish({ stillRunning: !exited }), observeMs);
  });
}

function fatalExit(err) {
  const message = err && err.stack ? err.stack : String(err);
  log('FATAL ' + message);
  record('验收进程异常', false, err && err.message ? err.message : String(err));
  // 进程级兜底同样不允许把所有异常都写成环境冲突
  const signature = classifyLaunchError(message);
  const failed = checks.filter((item) => !item.ok).length;
  writeTable({
    envConflict: false,
    envConflictCandidate: Boolean(signature),
    envSignature: signature || '',
    errorCode: signature ? 'E_LAUNCH_ENV_SIGNATURE' : 'E_FATAL',
    error: err && err.message ? err.message : String(err),
    passed: checks.length - failed,
    failed,
  });
  process.exit(signature ? 2 : 1);
}

// 只认可本脚本明确标记的匿名健康检查，不能按所有 401 白名单放行。
const NEGATIVE_HEADER = 'x-jiuri-acceptance-negative';

/**
 * 冷启动期的 503 是**设计内状态**，不是缺陷。
 *
 * 原引擎（legacy）在窗口显示后还要几十秒才就绪，这期间网关对 agent 路由返回
 * 503 E_LEGACY_API，前端用有界退避重试顶住（见 api-client.ts 的 ENGINE_WARMUP_*）。
 * 把这段计入故障，等于把「引擎正在启动」判成产品坏了；反过来无条件放行 503
 * 又会把真正的 503 永久洗白。所以只在「明确期待 legacy 且尚未确认就绪」这个
 * 窗口内放行，就绪之后出现的 503 仍然是故障。
 */
function createErrorTracker(phase, options = {}) {
  const coldStart = options.coldStart || (() => false);
  const httpErrors = [];
  const consoleEvents = [];
  const requestFailures = [];
  const eventStreams = new Set();
  // 只认本机回环上的 /api/v1 请求：外部请求的 503 绝不因「冷启动」被放行。
  const isLocalApi = (url) => {
    try {
      const parsed = new URL(url);
      const loopback = ['127.0.0.1', 'localhost', '[::1]', '::1'].includes(parsed.hostname);
      return loopback && parsed.pathname.startsWith('/api/v1/');
    } catch {
      return false;
    }
  };
  return {
    httpErrors, consoleEvents, requestFailures,
    response(response) {
      const status = response.status();
      const request = response.request();
      if (status === 200 && request.method() === 'GET' && isLocalApi(response.url())
          && /\/agent\/sessions\/[^/]+\/events\/stream(?:\?|$)/.test(response.url())
          && String(response.headers?.()['content-type'] || '').includes('text/event-stream')) {
        eventStreams.add(request);
      }
      if (status < 400) return;
      const url = response.url();
      let isHealth = false;
      try { isHealth = new URL(url).pathname === '/api/v1/health'; } catch { /* 未知 URL 不是负向例 */ }
      const expected401 = status === 401 && isHealth && request.method() === 'GET'
        && phase() === '页面内 API 鉴权生效'
        && request.headers()[NEGATIVE_HEADER] === 'anonymous-health-401';
      const expectedWarmup = status === 503 && coldStart() && isLocalApi(url);
      httpErrors.push({ url, status, method: request.method(), phase: phase(),
        expected: expected401, expectedWarmup });
    },
    console(msg) {
      if (msg.type() !== 'error') return;
      const location = msg.location();
      consoleEvents.push({ text: msg.text(), url: location.url || '',
        line: location.lineNumber, column: location.columnNumber, phase: phase() });
    },
    requestFailed(request) {
      const failure = request.failure();
      const item = { url: request.url(), method: request.method(), phase: phase(),
        error: failure ? failure.errorText : 'unknown' };
      if (eventStreams.has(request) && item.error === 'net::ERR_ABORTED') item.expected = true;
      requestFailures.push(item);
    },
    summarize() {
      const consoleDetails = consoleEvents.map((event) => {
        // Chromium 的资源错误 console 可归因时才视为已知负向；缺 URL 不猜测。
        const attributed = httpErrors.find((item) => item.url === event.url
          && item.phase === event.phase && (item.expected || item.expectedWarmup));
        const expected = Boolean(attributed) && (
          (attributed.expected && /Failed to load resource:.*\b401\b/i.test(event.text))
          || (attributed.expectedWarmup && /Failed to load resource:.*\b503\b/i.test(event.text))
        );
        return { ...event, expected };
      });
      return { httpErrors, consoleDetails, requestFailures };
    },
  };
}

function httpGet(url, headers = {}, timeout = 5000) {
  return new Promise((resolve, reject) => {
    const req = http.get(url, { headers, timeout }, (res) => {
      let body = '';
      res.setEncoding('utf8');
      res.on('data', (chunk) => { body += chunk; });
      res.on('end', () => resolve({ status: res.statusCode, headers: res.headers, body }));
    });
    req.on('timeout', () => req.destroy(new Error('timeout')));
    req.on('error', reject);
  });
}

function pidAlive(pid) {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}

async function main() {
  fs.mkdirSync(EVIDENCE, { recursive: true });
  fs.mkdirSync(DATA_DIR, { recursive: true });
  const { _electron } = require(path.join(SHELL_DIR, 'node_modules', 'playwright'));

  const env = { ...process.env };
  delete env.ELECTRON_RUN_AS_NODE;
  // 受限会话里 crashpad handler 连不上会让 Electron 在加载 main 之前退出（0xFFFF7003）。
  // 产品启动路径不设这个变量；这里只是让验收在沙箱内可复现。
  env.ELECTRON_DISABLE_CRASH_REPORTER = '1';
  env.JIURI_PYTHON = process.env.JIURI_PYTHON || 'python';
  if (process.env.JIURI_EXPECT_LEGACY === '1') {
    delete env.JIURI_NO_LEGACY;
  } else {
    env.JIURI_NO_LEGACY = '1';
  }
  env.JIURI_SHELL_HEADLESS = '1';

  // 启动模式必须显式记录：compat 跑通不等于正常入口跑通（方案 §3.5）。
  // 打包场景一律走 launcher（用户入口），由 --compat-mode 决定是否加兼容参数；
  // 验收脚本自己往 argv 里塞 --no-sandbox 就是「compat 冒充 normal」。
  const appExe = process.env.JIURI_APP_EXE || '';
  const compat = process.env.JIURI_COMPAT_MODE === '1';
  const mode = appExe ? (compat ? 'compat' : 'normal') : 'dev';

  const args = [`--data-dir=${DATA_DIR}`];
  if (compat) args.push('--compat-mode');

  const launchOptions = appExe
    ? { executablePath: appExe, args, cwd: path.dirname(appExe), env, timeout: 90000 }
    : { args: ['.', ...args], cwd: SHELL_DIR, env, timeout: 90000 };
  record('启动模式', true, `mode=${mode} exe=${appExe || '(dev electron)'} args=${args.join(' ')}`);

  let app;
  try {
    app = await _electron.launch(launchOptions);
  } catch (err) {
    const message = err && err.message ? err.message : String(err);
    record('启动 Electron 应用', false, message);

    // R2-02（对照独立验收 A2）：启动失败**不能**一律写成环境冲突。
    // 这里只负责如实上报「签名 + 退出码 + 直接 spawn 的真实 stderr」，
    // 是否构成环境证据由门禁脚本用同一二进制的 A/B 对照来判定。
    const signature = classifyLaunchError(message);
    const probe = await spawnProbe(appExe, args, mode);
    const failed = checks.filter((item) => !item.ok).length;
    writeTable({
      mode,
      envConflict: false,
      envConflictCandidate: Boolean(signature),
      envSignature: signature || '',
      errorCode: signature ? 'E_LAUNCH_ENV_SIGNATURE' : 'E_LAUNCH_FAILED',
      error: message,
      launch: {
        executablePath: appExe,
        args,
        cwd: appExe ? path.dirname(appExe) : SHELL_DIR,
        env: envAllowList(),
      },
      spawnProbe: probe,
      passed: checks.length - failed,
      failed,
    });
    // 2 = 自称可能是环境因素（门禁还要 A/B 对照才认）；1 = 就是失败
    return signature ? 2 : 1;
  }

  const pageErrors = [];
  // 冷启动窗口：从「明确期待 legacy」开始，到就绪检查确认通过为止。
  // 未期待 legacy 时自始为 false —— 那种配置下 503 就是真故障，不许放行。
  let coldStart = process.env.JIURI_EXPECT_LEGACY === '1';
  const tracker = createErrorTracker(() => currentPhase, {
    coldStart: () => coldStart,
  });
  let win;

  try {
    win = await app.firstWindow({ timeout: 90000 });
    win.on('pageerror', (err) => pageErrors.push(err.message));
    win.on('console', (msg) => tracker.console(msg));
    win.on('response', (response) => tracker.response(response));
    win.on('requestfailed', (request) => tracker.requestFailed(request));

    await win.waitForFunction(
      () => Boolean(window.__JIURI_BOOTSTRAP__ && window.jiuriDesktop),
      null,
      { timeout: 60000 },
    );

    // 主进程要等 did-finish-load + renderer-ready 才 show，这里显式等窗口真正可见
    let visible = false;
    for (let i = 0; i < 120; i += 1) {
      visible = await app.evaluate(({ BrowserWindow }) => {
        const target = BrowserWindow.getAllWindows()[0];
        return Boolean(target && target.isVisible());
      });
      if (visible) break;
      await new Promise((resolve) => setTimeout(resolve, 250));
    }
    record('窗口在 30s 内显示', visible, visible ? 'isVisible=true' : 'isVisible=false');

    const bootstrap = await win.evaluate(() => window.__JIURI_BOOTSTRAP__);
    const origin = new URL(win.url()).origin;

    await check('窗口可见且非白屏', async () => {
      const stillVisible = await app.evaluate(({ BrowserWindow }) => {
        const target = BrowserWindow.getAllWindows()[0];
        return Boolean(target && target.isVisible());
      });
      assert(stillVisible, '窗口未显示');
      const appChildren = await win.evaluate(() => {
        const root = document.querySelector('#app');
        return root ? root.children.length : 0;
      });
      assert(appChildren > 0, '#app 没有渲染任何节点');
      return `visible=${stillVisible} appChildren=${appChildren}`;
    });

    await check('bootstrap 注入完整', async () => {
      assert(bootstrap, '缺少 __JIURI_BOOTSTRAP__');
      assert(bootstrap.apiBaseUrl === origin, `apiBaseUrl=${bootstrap.apiBaseUrl} origin=${origin}`);
      assert(typeof bootstrap.sessionToken === 'string' && bootstrap.sessionToken.length >= 32,
        'sessionToken 缺失或过短');
      // 期望值来自壳元数据（派生自版本单源），这里不写第二份版本号
      const meta = JSON.parse(fs.readFileSync(
        path.join(ROOT, 'desktop', 'electron', 'build-meta.json'), 'utf8'));
      assert(bootstrap.appVersion === meta.appVersion,
        `appVersion=${bootstrap.appVersion} 期望 ${meta.appVersion}`);
      assert(bootstrap.buildId === meta.buildId,
        `buildId=${bootstrap.buildId} 期望 ${meta.buildId}`);
      assert(bootstrap.desktop === true, 'desktop 标记缺失');
      return `version=${bootstrap.appVersion} build=${bootstrap.buildId}`;
    });

    await check('preload 桌面桥可用', async () => {
      const host = await win.evaluate(() => window.jiuriDesktop.host);
      assert(host === 'electron', `host=${host}`);
      const info = await win.evaluate(() => window.jiuriDesktop.appInfo());
      assert(info && info.buildId === bootstrap.buildId, 'APP_INFO buildId 不一致');
      return `host=${host} workerPid=${info.pid}`;
    });

    if (process.env.JIURI_EXPECT_LEGACY === '1') {
      await check('原引擎兼容层就绪', async () => {
        const deadline = Date.now() + 180000;
        let info = null;
        while (Date.now() < deadline) {
          try {
            info = await win.evaluate(() => window.jiuriDesktop.legacyInfo());
          } catch (err) {
            info = { ready: false, error: err.message };
          }
          if (info && info.ready) break;
          await win.waitForTimeout(2000);
        }
        assert(info && info.ready, `legacy 未就绪: ${JSON.stringify(info)}`);
        return `engine=${info.engine} baseUrl=${info.baseUrl}`;
      });
      // 就绪之后不再有「引擎正在启动」这个借口：其后的 503 一律算故障。
      coldStart = false;
    }

    await check('页面内 API 鉴权生效', async () => {
      const ok = await win.evaluate(async (token) => {
        const res = await fetch('/api/v1/health', {
          headers: { Authorization: 'Bearer ' + token },
        });
        return { status: res.status, body: await res.json() };
      }, bootstrap.sessionToken);
      assert(ok.status === 200, `带 token 健康检查 HTTP ${ok.status}`);
      // 版本号只有一处来源（backend/jiuri/version.py → build-meta → bootstrap.appVersion）。
      // 这里不再写死数字：写死就会在每次 bump 后把「页面 vs 后端不一致」误报成产品缺陷。
      assert(bootstrap && bootstrap.appVersion, 'bootstrap 未提供 appVersion，无法比对');
      assert(ok.body.app.version === bootstrap.appVersion,
        `健康检查版本与页面 bootstrap 不一致: api=${ok.body.app.version} bootstrap=${bootstrap.appVersion}`);
      const denied = await win.evaluate(async () => {
        const res = await fetch('/api/v1/health', {
          headers: { 'X-Jiuri-Acceptance-Negative': 'anonymous-health-401' },
        });
        return res.status;
      });
      assert(denied === 401, `无 token 健康检查 HTTP ${denied}`);
      return `authorized=200 anonymous=${denied}`;
    });

    await check('文档响应带 CSP nonce', async () => {
      const response = await win.reload({ waitUntil: 'domcontentloaded' });
      const headers = response ? response.headers() : {};
      const csp = headers['content-security-policy'] || '';
      assert(csp.includes("script-src 'self' 'nonce-"), `CSP=${csp}`);
      assert(csp.includes("object-src 'none'"), 'CSP 缺少 object-src none');
      const nonce = /'nonce-([A-Za-z0-9_-]+)'/.exec(csp);
      assert(nonce, 'CSP 缺少 nonce');
      const injected = await win.evaluate(() => {
        const script = document.querySelector('script[nonce]');
        return script ? script.nonce : '';
      });
      assert(injected === nonce[1], '注入脚本 nonce 与响应头不一致');
      return `nonce=${nonce[1].slice(0, 8)}…`;
    });

    await check('外链导航被拦截', async () => {
      const before = win.url();
      await win.evaluate(() => { window.location.href = 'https://example.com/'; }).catch(() => {});
      await win.waitForTimeout(1500);
      const after = win.url();
      assert(after.startsWith(origin), `导航到了 ${after}`);
      assert(after === before || after.startsWith(origin), 'URL 已离开应用源');
      return `仍停留在 ${after}`;
    });

    await check('window.open 被拒绝', async () => {
      const opened = await win.evaluate(() => {
        const handle = window.open('https://example.com/', '_blank');
        return handle === null;
      });
      assert(opened, 'window.open 返回了窗口');
      return 'window.open -> null';
    });

    await check('合成 File 拖放不产生假路径', async () => {
      await win.evaluate(() => {
        const transfer = new DataTransfer();
        transfer.items.add(new File(['x'], '合成素材.mp4', { type: 'video/mp4' }));
        window.dispatchEvent(new DragEvent('drop', {
          dataTransfer: transfer, bubbles: true, cancelable: true,
        }));
      });
      await win.waitForTimeout(800);
      const queued = await win.evaluate(() => window.jiuriDesktop.takeDroppedFiles());
      assert(Array.isArray(queued) && queued.length === 0, `队列出现 ${queued.length} 条路径`);
      const outcome = await win.evaluate(async () => {
        try {
          await window.jiuriDesktop.resolveDroppedFiles([new File(['x'], 'a.mp4')]);
          return 'resolved';
        } catch (err) {
          return 'rejected:' + err.message;
        }
      });
      assert(outcome !== 'resolved', '合成 File 被解析出了路径');
      const bodyText = await win.locator('body').innerText();
      assert(!bodyText.includes('D:\\素材\\'), '页面出现编造的 D:\\素材 路径');
      return outcome.slice(0, 120);
    });

    await check('渲染进程无未捕获异常', async () => {
      assert(pageErrors.length === 0, pageErrors.join(' | '));
      return `pageErrors=0 consoleErrors=${tracker.consoleEvents.length}；仅未捕获异常，不代表业务无错误`;
    });

    await check('退出后端口释放且 worker 结束', async () => {
      const info = await win.evaluate(() => window.jiuriDesktop.appInfo());
      const workerPid = info.pid;
      const baseUrl = origin;
      await win.evaluate(() => window.close()).catch(() => {});
      const exited = await new Promise((resolve) => {
        const timer = setTimeout(() => resolve(false), 30000);
        app.process().once('exit', () => { clearTimeout(timer); resolve(true); });
      });
      assert(exited, '应用 30s 内未退出');
      let refused = false;
      try {
        await httpGet(baseUrl + '/api/v1/health', {}, 2000);
      } catch {
        refused = true;
      }
      assert(refused, '退出后端口仍在监听');
      assert(!pidAlive(workerPid), `worker ${workerPid} 仍在运行`);
      return `worker ${workerPid} 已结束，端口已释放`;
    });
  } catch (err) {
    record('GUI 验收流程', false, err && err.message ? err.message : String(err));
  } finally {
    try {
      if (app) await app.close();
    } catch {
      /* 已退出 */
    }
  }

  const diagnostics = tracker.summarize();
  const unexpected = [
    ...diagnostics.httpErrors.filter((item) => !item.expected && !item.expectedWarmup),
    ...diagnostics.consoleDetails.filter((item) => !item.expected),
    ...diagnostics.requestFailures.filter((item) => !item.expected),
  ];
  const warmup = diagnostics.httpErrors.filter((item) => item.expectedWarmup).length;
  record('已观察的 HTTP、console 和网络错误', unexpected.length === 0,
    `unexpected=${unexpected.length} expectedHttp401=${diagnostics.httpErrors.filter((item) => item.expected).length}`
    + ` warmup503=${warmup}（仅限 legacy 就绪前的本机 503）；详情见 JSON`);
  const consoleErrors = tracker.consoleEvents.map((item) => item.text);
  const summary = writeTable({ mode, pageErrors, consoleErrors, ...diagnostics,
    coverage: '仅 Electron 薄壳 GUI 冒烟；不覆盖真实模型、Agent、媒体执行、安装卸载或完整业务。监听从 firstWindow 返回后开始。' });
  return summary.failed === 0 ? 0 : 1;
}

if (require.main === module) {
  process.on('unhandledRejection', fatalExit);
  process.on('uncaughtException', fatalExit);
  main().then((code) => process.exit(code)).catch(fatalExit);
}
module.exports = { createErrorTracker };
