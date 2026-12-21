'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const { createHash, randomUUID } = require('node:crypto');
const net = require('node:net');
const { chromium } = require('../desktop/electron/node_modules/playwright');

function options() {
  const result = {};
  for (let index = 2; index < process.argv.length; index += 1) {
    const name = process.argv[index];
    if (name === '--help' || name === '--headed') result[name.slice(2)] = true;
    else {
      assert.ok(['--lab', '--exe', '--port'].includes(name), `未知参数：${name}`);
      const value = process.argv[++index];
      assert.ok(value && !value.startsWith('--'), `${name} 缺少参数`);
      result[name.slice(2)] = value;
    }
  }
  return result;
}

const args = options();
if (args.help) {
  console.log('node scripts/verify_subtitle_pagination_ui.cjs --lab <证据目录> [--exe <Chrome/Chromium/Edge.exe>] [--port <端口>] [--headed]\n'
    + '环境变量：JIURI_SUBTITLE_LAB、JIURI_BROWSER_EXE。默认随机端口、无头真实浏览器。\n'
    + '自动启动前端 Vite；使用真实 SubtitleWorkspace 与会话 store，HTTP fixture 将字幕保存到本次运行目录。\n'
    + '每次在 lab 下建立独立运行目录。验证范围为浏览器组件与 HTTP fixture，不启动业务后端或桌面壳。');
  process.exit(0);
}

const root = path.resolve(__dirname, '..');
const lab = args.lab || process.env.JIURI_SUBTITLE_LAB;
assert.ok(lab, '请指定 --lab 或 JIURI_SUBTITLE_LAB');
const runDir = path.join(path.resolve(lab), `pagination-${Date.now()}-${randomUUID().slice(0, 8)}`);
fs.mkdirSync(runDir, { recursive: true });
const sessionId = `pagination-${randomUUID()}`;
const assetId = 'pagination-fixture-video';
const prefix = `/api/v1/agent/sessions/${sessionId}`;
const documentFile = path.join(runDir, 'subtitle-document.json');
const original = {
  document_id: `subtitle-${sessionId}`, session_id: sessionId, asset_id: assetId, revision: 1,
  cues: Array.from({ length: 2000 }, (_, index) => ({
    cue_id: `cue-${index + 1}`, start: index * 2, end: index * 2 + 1,
    text: `阅读内容第${index + 1}条`,
  })), created_at: new Date().toISOString(), updated_at: new Date().toISOString(),
};
original.cues[1980].text = original.cues[10].text;
fs.writeFileSync(documentFile, JSON.stringify(original, null, 2));
const report = {
  ok: false, startedAt: new Date().toISOString(), mode: 'real-browser-vite-http-fixture',
  sessionId, assetId, runDir, supplierCalls: 0, checks: [], measurements: [],
  requests: [], blockedRequests: [], errors: [], screenshots: [],
  sourceSha256: createHash('sha256').update(fs.readFileSync(path.join(root,
    'frontend/src/components/agent/SubtitleWorkspace.vue'))).digest('hex'),
};
let browser;
let page;
let server;
let origin;
let saves = 0;

function snapshot() {
  return {
    session: { session_id: sessionId, workspace: 'agent', state: 'idle', plan_revision: 0,
      asset_manifest_revision: 1, material_root: '', output_dir: '', last_run_id: '' },
    manifest: { revision: 1, assets: [{ asset_id: assetId, name: '分页验收素材.mp4',
      path: '/fixture/pagination.mp4', duration: 4000 }], errors: [] },
    subtitle_draft: JSON.parse(fs.readFileSync(documentFile, 'utf8')),
    plan: null, tools: [], pending_confirmations: [], active_run_id: '', watching_tasks: [], events_seq: 0,
  };
}

async function body(request) {
  const chunks = [];
  let bytes = 0;
  for await (const chunk of request) {
    bytes += chunk.length;
    assert.ok(bytes <= 2 * 1024 * 1024, 'fixture 请求超过 2MB');
    chunks.push(chunk);
  }
  return JSON.parse(Buffer.concat(chunks).toString('utf8'));
}

function json(response, value, status = 200) {
  response.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' });
  response.end(JSON.stringify(value));
}

async function fixture(request, response) {
  const pathname = new URL(request.url, 'http://127.0.0.1').pathname;
  report.requests.push({ method: request.method, pathname });
  if (request.method === 'GET' && pathname === prefix) return json(response, snapshot());
  if (request.method === 'GET' && pathname === `${prefix}/messages`) return json(response, { messages: [] });
  if (request.method === 'GET' && pathname === `${prefix}/events`) return json(response, { events: [], latest_seq: 0 });
  if (request.method === 'GET' && pathname === `${prefix}/events/stream`) {
    response.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-store' });
    response.write(': fixture connected\n\n');
    return;
  }
  if (request.method === 'POST' && pathname === `${prefix}/tools/get_subtitle_draft`) {
    return json(response, { ok: true, result: { subtitle_draft: snapshot().subtitle_draft } });
  }
  if (request.method === 'POST' && pathname === `${prefix}/tools/save_subtitle_draft`) {
    const payload = await body(request);
    fs.writeFileSync(path.join(runDir, 'save-request.json'), JSON.stringify(payload, null, 2));
    const current = snapshot().subtitle_draft;
    assert.equal(payload.args.asset_id, assetId);
    assert.equal(payload.args.base_revision, current.revision);
    assert.ok(payload.args.client_request_id);
    assert.equal(payload.args.cues.length, 2000);
    const saved = { ...current, cues: payload.args.cues, revision: current.revision + 1,
      updated_at: new Date().toISOString() };
    fs.writeFileSync(documentFile, JSON.stringify(saved, null, 2));
    saves += 1;
    return json(response, { ok: true, tool_call_id: 'fixture-save', result: { subtitle_draft: saved } });
  }
  report.blockedRequests.push({ method: request.method, pathname });
  return json(response, { error: { message: `fixture 禁止请求：${pathname}` } }, 403);
}

const entry = `
import { createApp, h, nextTick } from 'vue';
import { createPinia } from 'pinia';
import SubtitleWorkspace from '/src/components/agent/SubtitleWorkspace.vue';
import { useAgentSessionStore } from '/src/stores/agent-session-store.ts';
window.__JIURI_BOOTSTRAP__ = { apiBaseUrl: location.origin, sessionToken: '', appVersion: 'fixture', desktop: false, frontendMode: 'dev' };
window.__paginationEvidence = { positions: [], maxCards: 0, longTasks: [] };
if (PerformanceObserver.supportedEntryTypes.includes('longtask')) {
  new PerformanceObserver(list => {
    for (const item of list.getEntries()) window.__paginationEvidence.longTasks.push({ startTime: item.startTime, duration: item.duration });
  }).observe({ type: 'longtask', buffered: true });
}
const pinia = createPinia();
const store = useAgentSessionStore(pinia);
const state = await fetch(${JSON.stringify(prefix)}).then(response => response.json());
store.sessionId = state.session.session_id;
store.snapshot = state;
const sample = () => {
  window.__paginationEvidence.maxCards = Math.max(window.__paginationEvidence.maxCards,
    document.querySelectorAll('[data-testid="subtitle-cue"]').length);
};
new MutationObserver(sample).observe(document.getElementById('app'), { childList: true, subtree: true });
const started = performance.now();
createApp({ render: () => h(SubtitleWorkspace, { onPreviewPosition: (assetId, start) => {
  window.__paginationEvidence.positions.push({ assetId, start });
} }) }).use(pinia).mount('#app');
await nextTick();
await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
sample();
window.__paginationEvidence.mountToPaintMs = performance.now() - started;
window.__paginationEvidence.ready = true;
`;

async function startHarness() {
  const { createServer } = await import(pathToFileURL(path.join(root, 'frontend/node_modules/vite/dist/node/index.js')).href);
  const entryPath = '/__subtitle_pagination_entry__.js';
  const virtualId = '\0subtitle-pagination-entry';
  let port = Number(args.port || 0);
  assert.ok(Number.isInteger(port) && port >= 0 && port <= 65535, '端口无效');
  if (!port) {
    port = await new Promise((resolve, reject) => {
      const probe = net.createServer();
      probe.on('error', reject);
      probe.listen(0, '127.0.0.1', () => {
        const selected = probe.address().port;
        probe.close(() => resolve(selected));
      });
    });
  }
  server = await createServer({
    root: path.join(root, 'frontend'), configFile: path.join(root, 'frontend/vite.config.ts'),
    cacheDir: path.join(runDir, 'vite-cache'),
    optimizeDeps: { noDiscovery: true, include: [], entries: [] },
    server: { host: '127.0.0.1', port, strictPort: true, open: false, proxy: {}, hmr: false },
    plugins: [{
      name: 'subtitle-pagination-fixture',
      resolveId(id) { if (id === entryPath) return virtualId; },
      load(id) { if (id === virtualId) return entry; },
      configureServer(vite) {
        vite.middlewares.use((request, response, next) => {
          if (request.url.startsWith('/api/')) {
            fixture(request, response).catch(error => {
              report.errors.push(`fixture: ${error.message}`);
              json(response, { error: { message: error.message } }, 500);
            });
            return;
          }
          if (request.url.split('?')[0] !== '/__subtitle_pagination__.html') return next();
          const html = '<!doctype html><html lang="zh-CN"><head><meta charset="UTF-8"><title>字幕分页浏览器验收</title>'
            + '<style>body{margin:20px;font-family:Arial,sans-serif;background:#fff;color:#222;'
            + '--text-body:#222;--text-title:#111;--text-muted:#666;--border:#ccc;--surface-card:#fff;--brand:#2864c8;--danger:#b00}'
            + '#app{max-width:1100px;margin:auto}</style></head><body><div id="app"></div>'
            + '<script type="module" src="' + entryPath + '"></script></body></html>';
          response.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
          response.end(html);
        });
      },
    }],
  });
  await server.listen();
  origin = `http://127.0.0.1:${server.httpServer.address().port}`;
  report.origin = origin;
}

async function check(name, action, continueOnFailure = false) {
  try {
    const detail = await action();
    report.checks.push({ name, ok: true, detail });
  } catch (error) {
    report.checks.push({ name, ok: false, error: error.message });
    if (!continueOnFailure) throw error;
  }
}

async function measure(name, action) {
  const started = await page.evaluate(() => performance.now());
  await action();
  const finished = await page.evaluate(() => new Promise(resolve => {
    requestAnimationFrame(() => requestAnimationFrame(() => resolve(performance.now())));
  }));
  report.measurements.push({ name, elapsedMs: Math.round((finished - started) * 100) / 100,
    scope: 'browser performance.now including Playwright interaction and two animation frames' });
}

async function capture(name) {
  await page.screenshot({ path: path.join(runDir, name), fullPage: true });
  report.screenshots.push(name);
}

async function run() {
  try {
    const executablePath = args.exe || process.env.JIURI_BROWSER_EXE || [
      'C:/Program Files/Google/Chrome/Application/chrome.exe',
      'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
    ].find(filename => fs.existsSync(filename));
    assert.ok(executablePath && fs.existsSync(executablePath), '请用 --exe 指定 Chrome/Chromium/Edge');
    await startHarness();
    browser = await chromium.launch({ executablePath, headless: !args.headed });
    report.browser = { version: browser.version(), executablePath, headless: !args.headed };
    const context = await browser.newContext({ viewport: { width: 1340, height: 954 }, serviceWorkers: 'block' });
    await context.route('**/*', route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== origin && !['data:', 'blob:'].includes(url.protocol)) {
        report.blockedRequests.push({ method: request.method(), origin: url.origin, pathname: url.pathname });
        return route.abort('blockedbyclient');
      }
      return route.continue();
    });
    page = await context.newPage();
    page.setDefaultTimeout(30000);
    page.on('pageerror', error => report.errors.push(error.message));
    const cards = page.getByTestId('subtitle-cue');
    const texts = page.getByTestId('subtitle-cue-text');
    const choosePage = async number => {
      await page.getByTestId('subtitle-page').selectOption(String(number));
      await page.waitForFunction(expected => document.querySelector('[data-testid="subtitle-cue"] strong')?.textContent
        === '字幕 ' + expected, (number - 1) * 50 + 1);
    };
    await check('加载2000条，仅挂载50张编辑卡片', async () => {
      await page.goto(`${origin}/__subtitle_pagination__.html`, { waitUntil: 'domcontentloaded' });
      await page.waitForFunction(() => window.__paginationEvidence?.ready);
      assert.equal(await cards.count(), 50);
      assert.equal(await cards.locator('input, textarea').count(), 150);
      assert.match(await page.getByTestId('subtitle-page-info').innerText(), /1 \/ 40 页/);
      report.initialRender = await page.evaluate(() => window.__paginationEvidence);
      await capture('01-first-page.png');
      return { totalCues: 2000, cards: 50, editorFields: 150, mountToPaintMs: report.initialRender.mountToPaintMs };
    });
    await check('第一页与末页编辑往返保留', async () => {
      await measure('first-page-edit', () => texts.first().fill('第一页浏览器修改'));
      await measure('jump-to-page-40', () => choosePage(40));
      assert.equal(await cards.count(), 50);
      await measure('last-page-edit', () => texts.last().fill('末页浏览器修改'));
      await measure('return-to-page-1', () => choosePage(1));
      assert.equal(await texts.first().inputValue(), '第一页浏览器修改');
      await choosePage(40);
      assert.equal(await texts.last().inputValue(), '末页浏览器修改');
      await choosePage(1);
    });
    await check('重复定位跳到第40页并发出准确播放定位事件', async () => {
      const duplicate = page.getByTestId('subtitle-duplicate-locate').filter({ hasText: /^定位字幕 1981$/ });
      await measure('duplicate-locate-page-40', () => duplicate.click());
      assert.match(await page.getByTestId('subtitle-page-info').innerText(), /40 \/ 40 页/);
      assert.equal(await page.locator('.subtitle-cue-located strong').innerText(), '字幕 1981');
      const positions = await page.evaluate(() => window.__paginationEvidence.positions);
      assert.deepEqual(positions.at(-1), { assetId, start: 3960 });
      const geometry = await page.locator('.subtitle-cue-located').evaluate(element => {
        const target = element.getBoundingClientRect();
        const container = element.parentElement.getBoundingClientRect();
        return { targetTop: target.top, targetBottom: target.bottom,
          containerTop: container.top, containerBottom: container.bottom,
          scrollTop: element.parentElement.scrollTop,
          visible: target.top >= container.top - 1 && target.bottom <= container.bottom + 1 };
      });
      report.duplicateLocation = { page: 40, cue: 1981, previewEvent: positions.at(-1), ...geometry };
      await capture('02-duplicate-location.png');
      assert.ok(geometry.visible, '定位卡片未滚入页内可视区');
      return report.duplicateLocation;
    }, true);
    await check('保存HTTP请求包含完整2000条，接口及磁盘读回一致', async () => {
      const pending = page.waitForResponse(response => response.request().method() === 'POST'
        && response.url().endsWith('/tools/save_subtitle_draft'));
      await page.getByTestId('subtitle-save').click();
      const response = await pending;
      assert.equal(response.status(), 200);
      const payload = response.request().postDataJSON();
      const expected = structuredClone(original.cues);
      expected[0].text = '第一页浏览器修改';
      expected[1999].text = '末页浏览器修改';
      assert.deepEqual(payload.args.cues, expected);
      const readbackResponse = await page.request.get(`${origin}${prefix}`);
      assert.equal(readbackResponse.status(), 200);
      const readback = (await readbackResponse.json()).subtitle_draft;
      assert.deepEqual(readback.cues, expected);
      assert.equal(readback.revision, 2);
      assert.deepEqual(JSON.parse(fs.readFileSync(documentFile, 'utf8')), readback);
      fs.writeFileSync(path.join(runDir, 'http-readback.json'), JSON.stringify(readback, null, 2));
      await page.getByTestId('subtitle-status').filter({ hasText: '已保存字幕 v2' }).waitFor();
      assert.equal(await page.getByTestId('subtitle-unsaved').count(), 0);
      assert.equal(saves, 1);
      await capture('03-saved.png');
      return { requestCues: payload.args.cues.length, readbackCues: readback.cues.length, revision: readback.revision };
    });
    await check('重载及浏览器刷新后跨页编辑持久恢复', async () => {
      await page.getByTestId('subtitle-reload').click();
      await page.getByTestId('subtitle-status').filter({ hasText: '已重载字幕 v2' }).waitFor();
      assert.equal(await texts.first().inputValue(), '第一页浏览器修改');
      await choosePage(40);
      assert.equal(await texts.last().inputValue(), '末页浏览器修改');
      report.beforeReload = await page.evaluate(() => window.__paginationEvidence);
      assert.ok(report.beforeReload.maxCards <= 50);
      await page.reload({ waitUntil: 'domcontentloaded' });
      await page.waitForFunction(() => window.__paginationEvidence?.ready);
      assert.equal(await texts.first().inputValue(), '第一页浏览器修改');
      await choosePage(40);
      assert.equal(await texts.last().inputValue(), '末页浏览器修改');
      assert.equal(await cards.count(), 50);
      await capture('04-reloaded-last-page.png');
    });
    await check('网络边界与浏览器错误检查', async () => {
      assert.deepEqual(report.errors, []);
      assert.deepEqual(report.blockedRequests, []);
      assert.equal(saves, 1);
      return { supplierCalls: 0, errors: 0, blockedRequests: 0 };
    });
    report.ok = report.checks.every(item => item.ok);
    if (!report.ok) process.exitCode = 1;
  } catch (error) {
    report.error = error.stack;
    process.exitCode = 1;
    if (page) {
      await capture('failure.png').catch(() => {});
      report.pageText = await page.locator('body').innerText().catch(() => '');
    }
  } finally {
    if (browser) await browser.close().catch(error => report.errors.push(error.message));
    if (server) await server.close().catch(error => report.errors.push(error.message));
    if (report.errors.length) { report.ok = false; process.exitCode = 1; }
    report.finishedAt = new Date().toISOString();
    const reportFile = path.join(runDir, 'pagination-ui-report.json');
    fs.writeFileSync(reportFile, JSON.stringify(report, null, 2));
    console.log(JSON.stringify({ ok: report.ok, report: reportFile, checks: report.checks, measurements: report.measurements }, null, 2));
    if (report.error) console.error(report.error);
  }
}

run().catch(error => { console.error(error); process.exitCode = 1; });
