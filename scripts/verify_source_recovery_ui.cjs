'use strict';
const fs = require('node:fs');
const path = require('node:path');
const net = require('node:net');
const assert = require('node:assert/strict');
const { pathToFileURL } = require('node:url');
const { chromium } = require('../desktop/electron/node_modules/playwright');
const root = path.resolve(__dirname, '..');
const args = {};
for (let index = 2; index < process.argv.length; index += 2) {
  assert.ok(['--lab', '--exe'].includes(process.argv[index]) && process.argv[index + 1]);
  args[process.argv[index].slice(2)] = process.argv[index + 1];
}
const lab = path.resolve(args.lab || path.join(root, 'artifacts/source-recovery-ui'), String(Date.now()));
fs.mkdirSync(lab, { recursive: true });
const report = { ok: false, mode: 'real-chrome-vite-http-isolated-store', supplierCalls: 0,
  checks: [], requests: [], errors: [], blocked: [], screenshots: [] };
let server;
let browser;
let page;
let scenario = 'rejected';
let recovered = false;
let prepared = false;
let detected = false;
const secret = 'C:/private/secret?token=internal';
const fail = code => ({ detail: { code, message: secret, detail: secret } });
const subtitle = { session_id: 'S1', document_id: 'SUB1', asset_id: 'A1', revision: 1,
  cues: [{ cue_id: 'C1', start: 0, end: 2, text: '字幕初稿' }] };
const precut = { session_id: 'S1', document_id: 'P1', asset_id: 'A1', revision: 1,
  detector: {}, candidates: [], source_duration: 10 };
const entry = `
import { createApp, h, reactive } from 'vue';
import { createPinia } from 'pinia';
import SubtitleWorkspace from '/src/components/agent/SubtitleWorkspace.vue';
import PrecutWorkspace from '/src/components/agent/PrecutWorkspace.vue';
import { apiClient } from '/src/services/api-client.ts';
window.__JIURI_BOOTSTRAP__ = {apiBaseUrl:location.origin, sessionToken:'', desktop:false};
const state=await fetch('/fixture/state').then(response=>response.json());
window.__recoveryStore=reactive({sessionId:'S1',snapshot:state,pendingConfirmations:[],running:false,
  callTool:(tool,args)=>apiClient.requestLegacy('/fixture/tools/'+tool,{method:'POST',body:JSON.stringify({args})}),
  async refresh(){this.snapshot=await fetch('/fixture/state').then(response=>response.json());}});
createApp({render:()=>h('main',[h(SubtitleWorkspace),h(PrecutWorkspace,{onPlanPrepared:()=>{window.__prepared=true;}})])}).use(createPinia()).mount('#app');
`;
function json(response, value, status = 200) {
  response.writeHead(status, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' });
  response.end(JSON.stringify(value));
}
async function fixture(request, response) {
  if (request.url === '/fixture/state') return json(response, {
    session: { session_id: 'S1', plan_revision: 0 }, manifest: { assets: [{ asset_id: 'A1', name: '测试.mp4' }] },
    subtitle_draft: subtitle, precut_draft: precut, plan: null,
    ...(recovered ? { subtitle_transcription_latest: { job_id: 'J1', asset_id: 'A1', state: 'succeeded' } } : {}),
  });
  const tool = request.url.split('/').pop();
  const chunks = []; for await (const chunk of request) chunks.push(chunk);
  const body = JSON.parse(Buffer.concat(chunks).toString() || '{}');
  report.requests.push({ tool, args: body.args });
  if (tool === 'start_subtitle_transcription') {
    if (scenario === 'rejected') return json(response, fail('E_MEDIA_SOURCE_CHANGED'), 422);
    if (scenario === 'unknown') return json(response, fail('E_SUBTITLE_SUBMIT_UNKNOWN'), 422);
    if (scenario === 'envelope') return json(response, { ok: false, result: { code: 'E_SUBTITLE_SUBMIT_REJECTED', message: '转写请求未被接受' } });
    return json(response, { ok: true, result: { job_id: 'J1', asset_id: 'A1', state: 'succeeded' } });
  }
  if (tool === 'inspect_silence_candidates') {
    detected = true;
    return json(response, { ok: true, result: { precut_draft: { ...precut, revision: 2 } } });
  }
  if (tool === 'preview_precut_mapping') return json(response, { ok: true, result: {
    asset_id: 'A1', revision: detected ? 2 : 1, subtitle_revision: 1, duration_seconds: 9,
    keep_ranges: [], removed_cue_ids: [], subtitle_review: { review_required: true,
      cues: [{ cue_id: 'Q1', original_cue_id: 'C1', start: scenario === 'changed-cut' && detected ? .2 : 0, end: 1, text: '映射初稿', needs_review: true }] },
  } });
  if (tool === 'prepare_precut_plan') {
    if (!prepared) return json(response, fail(scenario === 'timeout' ? 'E_MEDIA_SOURCE_TIMEOUT' : 'E_PRECUT_SOURCE_UNVERIFIED'), 422);
    assert.equal(body.args.reviewed_cues[0].text, scenario === 'changed-cut' ? '映射初稿' : '用户编辑保留');
    return json(response, { ok: true, result: { ready: true, plan: { session_id: 'S1' } } });
  }
  report.blocked.push(tool); return json(response, {}, 403);
}
async function check(name, action) {
  await action();
  const filename = `${report.checks.length + 1}.png`;
  await page.screenshot({ path: path.join(lab, filename), fullPage: true });
  report.screenshots.push(filename); report.checks.push({ name, ok: true });
}
async function captureState(filename) {
  await page.screenshot({ path: path.join(lab, filename), fullPage: true });
  report.screenshots.push(filename);
}
async function run() {
  try {
    const { createServer } = await import(pathToFileURL(path.join(root, 'frontend/node_modules/vite/dist/node/index.js')).href);
    const port = await new Promise(resolve => {
      const probe = net.createServer(); probe.listen(0, '127.0.0.1', () => {
        const selected = probe.address().port; probe.close(() => resolve(selected));
      });
    });
    server = await createServer({ root: path.join(root, 'frontend'), configFile: path.join(root, 'frontend/vite.config.ts'),
      cacheDir: path.join(lab, 'vite-cache'), optimizeDeps: { noDiscovery: true, include: [], entries: [] },
      server: { host: '127.0.0.1', port, strictPort: true, proxy: {}, hmr: false },
      plugins: [{ name: 'recovery-fixture', enforce: 'pre',
        resolveId(id) {
          if (id.endsWith('stores/agent-session-store') || id.endsWith('stores/agent-session-store.ts')) return '\0recovery-store';
          if (id === '/recovery-entry.js') return '\0recovery-entry';
        },
        load(id) {
          if (id === '\0recovery-store') return 'export const useAgentSessionStore=()=>window.__recoveryStore;';
          if (id === '\0recovery-entry') return entry;
        },
        configureServer(vite) { vite.middlewares.use((request, response, next) => {
          if (request.url.startsWith('/fixture/') || request.url.startsWith('/api/')) {
            fixture(request, response).catch(error => { report.errors.push(error.message); json(response, {}, 500); }); return;
          }
          if (request.url !== '/recovery.html') return next();
          response.setHeader('Content-Type', 'text/html; charset=utf-8');
          response.end('<!doctype html><html><head><meta charset="UTF-8"><style>body{font-family:Arial;margin:20px;--text-body:#222;--text-muted:#555;--border:#ccc;--surface-card:white}main{display:grid;grid-template-columns:1fr 1fr;gap:24px}</style></head><body><div id="app"></div><script type="module" src="/recovery-entry.js"></script></body></html>');
        }); },
      }] });
    await server.listen();
    const origin = `http://127.0.0.1:${port}`;
    browser = await chromium.launch({ executablePath: args.exe || 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true });
    report.browser = browser.version();
    const context = await browser.newContext({ viewport: { width: 1500, height: 1000 }, serviceWorkers: 'block' });
    await context.route('**/*', route => {
      if (new URL(route.request().url()).origin !== origin) { report.blocked.push('external'); return route.abort(); }
      return route.continue();
    });
    page = await context.newPage(); page.setDefaultTimeout(15000);
    page.on('pageerror', error => report.errors.push(error.message));
    const open = async () => {
      await page.goto(origin + '/recovery.html');
      await page.getByTestId('subtitle-allow-download').check();
    };
    await open();
    await check('HTTP422明确来源拒绝固定提示并允许再次操作', async () => {
      await page.getByTestId('subtitle-transcribe').click();
      await page.getByTestId('subtitle-error').filter({ hasText: '请新建作品' }).waitFor();
      assert.ok(!(await page.getByTestId('subtitle-transcribe').isDisabled()));
      assert.ok(!(await page.locator('body').innerText()).includes(secret));
      await captureState('source-rejected.png');
      const requestId = report.requests.at(-1).args.client_request_id;
      scenario = 'success'; await page.getByTestId('subtitle-transcribe').click();
      await page.getByTestId('subtitle-status').filter({ hasText: '本地识别已提交' }).waitFor();
      assert.notEqual(report.requests.at(-1).args.client_request_id, requestId);
    });
    await check('HTTP200明确业务拒绝可重试', async () => {
      scenario = 'envelope'; await open();
      await page.getByTestId('subtitle-transcribe').click();
      await page.getByTestId('subtitle-error').filter({ hasText: '转写请求未被接受' }).waitFor();
      assert.ok(!(await page.getByTestId('subtitle-transcribe').isDisabled()));
    });
    await check('未知提交保留锁定和恢复，读到原作业后解锁', async () => {
      scenario = 'unknown'; await open();
      await page.getByTestId('subtitle-transcribe').click();
      await page.getByTestId('subtitle-submit-unknown').waitFor();
      assert.ok(await page.getByTestId('subtitle-transcribe').isDisabled());
      await captureState('submission-unknown.png');
      await page.getByTestId('subtitle-recover-submission').click();
      assert.ok(await page.getByTestId('subtitle-transcribe').isDisabled());
      recovered = true;
      await page.getByTestId('subtitle-recover-submission').click();
      await page.getByTestId('subtitle-job').filter({ hasText: 'J1' }).waitFor();
      assert.ok(!(await page.getByTestId('subtitle-transcribe').isDisabled()));
      recovered = false;
    });
    await check('网络失败保留未知恢复', async () => {
      await open();
      await page.route('**/tools/start_subtitle_transcription', route => route.abort('failed'));
      await page.getByTestId('subtitle-transcribe').click();
      await page.getByTestId('subtitle-submit-unknown').waitFor();
      assert.ok(await page.getByTestId('subtitle-transcribe').isDisabled());
      await page.unroute('**/tools/start_subtitle_transcription');
    });
    for (const mode of ['source', 'timeout', 'changed-cut']) await check(`精剪${mode}失败恢复链与匹配编辑提交`, async () => {
      scenario = mode; prepared = false; detected = false; await open();
      await page.getByTestId('precut-preview-mapping').click();
      await page.getByTestId('precut-cue-text-Q1').fill('用户编辑保留');
      await page.getByTestId('precut-cue-check-Q1').check();
      await page.getByTestId('precut-prepare').click();
      await page.getByTestId('precut-error').filter({ hasText: mode === 'timeout' ? '稍后重新预览' : '检测停顿候选' }).waitFor();
      assert.ok(await page.getByTestId('precut-prepare').isDisabled());
      assert.equal(await page.getByTestId('precut-mapping').count(), 0);
      assert.equal(await page.getByTestId('precut-cue-text-Q1').inputValue(), '用户编辑保留');
      assert.ok(!(await page.locator('body').innerText()).includes(secret));
      await captureState(`precut-${mode}-invalidated.png`);
      if (mode !== 'timeout') {
        await page.getByTestId('precut-detect').click();
        await page.getByTestId('precut-status').filter({ hasText: '已更新候选' }).waitFor();
        assert.equal(await page.getByTestId('precut-cue-text-Q1').inputValue(), '用户编辑保留');
        assert.ok(await page.getByTestId('precut-prepare').isDisabled());
        await captureState(`precut-${mode}-after-detect.png`);
      }
      await page.getByTestId('precut-preview-mapping').click();
      await page.getByTestId('precut-mapping').waitFor();
      assert.equal(await page.getByTestId('precut-cue-text-Q1').inputValue(), mode === 'changed-cut' ? '映射初稿' : '用户编辑保留');
      await captureState(`precut-${mode}-remapped.png`);
      assert.ok(await page.getByTestId('precut-prepare').isDisabled());
      await page.getByTestId('precut-cue-check-Q1').check();
      prepared = true; await page.getByTestId('precut-prepare').click();
      await page.waitForFunction(() => window.__prepared === true);
    });
    assert.deepEqual(report.errors, []); assert.deepEqual(report.blocked, []); report.ok = true;
  } catch (error) {
    report.error = error.stack;
    if (page) await page.screenshot({ path: path.join(lab, 'failure.png'), fullPage: true }).catch(() => {});
  } finally {
    if (browser) await browser.close();
    if (server) await server.close();
    fs.writeFileSync(path.join(lab, 'report.json'), JSON.stringify(report, null, 2));
    console.log(JSON.stringify({ ok: report.ok, browser: report.browser, checks: report.checks, report: path.join(lab, 'report.json'), error: report.error }, null, 2));
    if (!report.ok) process.exitCode = 1;
  }
}
run().catch(error => { console.error(error); process.exitCode = 1; });
