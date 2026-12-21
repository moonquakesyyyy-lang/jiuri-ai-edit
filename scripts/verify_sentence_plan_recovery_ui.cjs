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
const lab = path.resolve(args.lab || path.join(root, 'artifacts/sentence-plan-recovery-ui'), String(Date.now()));
fs.mkdirSync(lab, { recursive: true });
const report = { ok: false, mode: 'real-chrome-controlled-http-isolated-store', supplierCalls: 0,
  checks: [], requests: [], errors: [], blocked: [], screenshots: [] };
let server;
let browser;
let page;
let revision = 4;
let sentenceRevision = 2;
let mode = 'unknown';
let refreshFailure = false;
let releasePlan;
const json = (response, value, status = 200) => {
  response.writeHead(status, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' });
  response.end(JSON.stringify(value));
};
async function fixture(request, response) {
  const pathname = new URL(request.url, 'http://localhost').pathname;
  const sid = pathname.split('/')[5];
  if (request.method === 'GET' && /\/agent\/sessions\/S[12]$/.test(pathname)) {
    if (refreshFailure) return json(response, { detail: { message: '受控刷新失败' } }, 503);
    return json(response, { session: { session_id: sid, plan_revision: revision }, plan: { session_id: sid, revision },
      manifest: { assets: [{ asset_id: 'A1', name: '测试素材.mp4' }] } });
  }
  if (request.method === 'GET' && pathname.endsWith('/sentences')) return json(response, {
    selection_version: `selection-${sentenceRevision}`, documents: [{ asset_id: 'A1', revision: sentenceRevision,
      source_fingerprint: { path: '/fixture/A1.mp4', size: 100, mtime_ns: 1 },
      cues: [{ cue_id: 'c1', start: 0, end: 2, text: '受控测试第一句' }, { cue_id: 'c2', start: 2, end: 4, text: '受控测试第二句' }] }],
  });
  if (request.method === 'POST' && pathname.endsWith('/sentences/plan')) {
    const chunks = []; for await (const chunk of request) chunks.push(chunk);
    const payload = JSON.parse(Buffer.concat(chunks).toString()); report.requests.push({ sid, mode, payload });
    if (mode === 'unknown') return json(response, { detail: { code: 'CONTROLLED_TIMEOUT', message: '受控响应超时' } }, 408);
    if (mode === 'blocked') return json(response, { detail: { code: 'E_SENTENCE_IDEMPOTENCY', message: '受控幂等冲突' } }, 409);
    if (mode === 'late') await new Promise(resolve => { releasePlan = resolve; });
    return json(response, { ready: true, plan: { session_id: sid, revision: 5 }, validation: { ok: true, checks: [], blockers: [] } });
  }
  report.blocked.push(pathname); return json(response, {}, 403);
}
const entry = `
import {createApp,h,reactive} from 'vue';
import {createPinia} from 'pinia';
import Workspace from '/src/components/agent/SentenceEditWorkspace.vue';
import {apiClient} from '/src/services/api-client.ts';
window.__JIURI_BOOTSTRAP__={apiBaseUrl:location.origin,sessionToken:'',desktop:false};
const state=await apiClient.requestLegacy('/agent/sessions/S1');
window.__planStore=reactive({sessionId:'S1',snapshot:state,error:'',async refresh(){try{this.snapshot=await apiClient.requestLegacy('/agent/sessions/'+this.sessionId);this.error='';}catch(error){this.error=error.message;}},backfill:async()=>{}});
const switchTo=async sid=>{window.__planStore.sessionId=sid;await window.__planStore.refresh();};
window.__focusCount=0;
createApp({render:()=>h('main',[h('nav',[
 h('button',{'data-testid':'lab-s1',onClick:()=>switchTo('S1')},'会话S1'),
 h('button',{'data-testid':'lab-s2',onClick:()=>switchTo('S2')},'会话S2'),
 h('button',{'data-testid':'lab-refresh',onClick:()=>window.__planStore.refresh()},'刷新远端方案')]),
 h(Workspace,{onFocusPlan:()=>{window.__focusCount++;}})])}).use(createPinia()).mount('#app');
`;
async function capture(name) {
  await page.screenshot({ path: path.join(lab, name + '.png'), fullPage: true }); report.screenshots.push(name + '.png');
}
async function check(name, action) {
  await action(); report.checks.push({ name, ok: true });
}
async function run() {
  try {
    const { createServer } = await import(pathToFileURL(path.join(root, 'frontend/node_modules/vite/dist/node/index.js')).href);
    const port = await new Promise((resolve, reject) => {
      const probe = net.createServer(); probe.on('error', reject);
      probe.listen(0, '127.0.0.1', () => { const selected = probe.address().port; probe.close(() => resolve(selected)); });
    });
    server = await createServer({ root: path.join(root, 'frontend'), configFile: path.join(root, 'frontend/vite.config.ts'),
      cacheDir: path.join(lab, 'vite-cache'), optimizeDeps: { noDiscovery: true, include: [], entries: [] },
      server: { host: '127.0.0.1', port, strictPort: true, proxy: {}, hmr: false },
      plugins: [{ name: 'plan-fixture', enforce: 'pre',
        resolveId(id) {
          if (id.endsWith('stores/agent-session-store') || id.endsWith('stores/agent-session-store.ts')) return '\0plan-store';
          if (id === '/plan-entry.js') return '\0plan-entry';
        },
        load(id) {
          if (id === '\0plan-store') return 'export const useAgentSessionStore=()=>window.__planStore;';
          if (id === '\0plan-entry') return entry;
        },
        configureServer(vite) { vite.middlewares.use((request, response, next) => {
          if (request.url.startsWith('/api/')) { fixture(request, response).catch(error => { report.errors.push(error.message); json(response, {}, 500); }); return; }
          if (request.url !== '/plan.html') return next();
          response.setHeader('Content-Type', 'text/html; charset=utf-8');
          response.end('<!doctype html><html><head><meta charset="UTF-8"><style>body{font-family:Arial;margin:24px;--text-body:#222;--text-muted:#555;--border:#ccc;--surface-card:white}main{max-width:1000px;margin:auto}</style></head><body><div id="app"></div><script type="module" src="/plan-entry.js"></script></body></html>');
        }); },
      }] });
    await server.listen(); const origin = `http://127.0.0.1:${port}`;
    browser = await chromium.launch({ executablePath: args.exe || 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true });
    report.browser = browser.version();
    const context = await browser.newContext({ viewport: { width: 1340, height: 954 }, serviceWorkers: 'block' });
    await context.route('**/*', route => {
      if (new URL(route.request().url()).origin !== origin) { report.blocked.push('external'); return route.abort(); }
      return route.continue();
    });
    page = await context.newPage(); page.setDefaultTimeout(15000);
    page.on('pageerror', error => report.errors.push(error.message));
    await page.goto(origin + '/plan.html');
    const plan = page.getByTestId('sentence-plan');
    const checkbox = page.getByTestId('sentence-replace-plan');
    const idle = () => page.waitForFunction(() => !document.querySelector('.sentence-fields')?.disabled);
    await idle();
    await check('408未知外部revision变化跨会话及句段刷新仍同payload恢复', async () => {
      await page.getByTestId('sentence-cue-check-A1-c1').check(); await checkbox.check();
      await plan.click(); await page.getByTestId('sentence-error').filter({ hasText: '受控响应超时' }).waitFor();
      const first = report.requests[0].payload;
      revision = 8; await page.getByTestId('lab-refresh').click();
      await page.waitForFunction(() => window.__planStore.snapshot.plan.revision === 8);
      assert.equal(await checkbox.isChecked(), false);
      await page.getByTestId('lab-s2').click(); await idle();
      sentenceRevision = 3;
      await page.getByTestId('lab-s1').click(); await idle();
      await page.getByTestId('sentence-reload').click(); await idle();
      assert.equal(await page.getByTestId('sentence-selected-item').count(), 0);
      assert.ok(!(await plan.isDisabled()));
      await capture('pending-original-request');
      mode = 'success'; await plan.click();
      await page.getByTestId('sentence-status').filter({ hasText: '当前剪辑方案 v8' }).waitFor();
      assert.deepEqual(report.requests[1].payload, first);
      assert.equal(await page.evaluate(() => window.__focusCount), 1);
      await capture('receipt-current-plan-v8');
    });
    await check('busy禁用替换且迟到成功不污染新会话', async () => {
      await page.getByTestId('sentence-cue-check-A1-c1').check(); await checkbox.check();
      mode = 'late'; await plan.click();
      assert.ok(await checkbox.isDisabled());
      const request = report.requests.at(-1).payload;
      await page.getByTestId('lab-s2').click(); await idle();
      assert.ok(releasePlan);
      const response = page.waitForResponse(value => value.request().method() === 'POST' && value.url().endsWith('/sentences/plan'));
      releasePlan(); await response;
      await page.getByTestId('lab-s1').click(); await idle();
      assert.equal(await page.evaluate(() => window.__focusCount), 1);
      mode = 'success'; await plan.click();
      await page.getByTestId('sentence-status').filter({ hasText: '当前剪辑方案 v8' }).waitFor();
      assert.deepEqual(report.requests.at(-1).payload, request);
    });
    await check('幂等冲突锁定原请求，明确选句变化才开启新id', async () => {
      await checkbox.check(); mode = 'blocked'; await plan.click();
      await page.getByTestId('sentence-error').filter({ hasText: '原请求已保留' }).waitFor();
      const previous = report.requests.at(-1).payload;
      assert.ok(await plan.isDisabled());
      await page.getByTestId('sentence-reload').click(); await idle(); assert.ok(await plan.isDisabled());
      await capture('idempotency-blocked');
      await page.getByTestId('sentence-cue-check-A1-c2').check(); mode = 'success';
      await plan.click(); await page.getByTestId('sentence-status').filter({ hasText: '当前剪辑方案 v8' }).waitFor();
      assert.notEqual(report.requests.at(-1).payload.client_request_id, previous.client_request_id);
    });
    await check('回执成功但刷新失败保留原请求恢复', async () => {
      refreshFailure = true; await plan.click();
      await page.getByTestId('sentence-error').filter({ hasText: '当前方案刷新未完成' }).waitFor();
      const previous = report.requests.at(-1).payload;
      refreshFailure = false; await plan.click();
      await page.getByTestId('sentence-status').filter({ hasText: '当前剪辑方案 v8' }).waitFor();
      assert.deepEqual(report.requests.at(-1).payload, previous); await capture('refresh-recovered');
    });
    assert.deepEqual(report.errors, []); assert.deepEqual(report.blocked, []); report.ok = true;
  } catch (error) { report.error = error.stack; if (page) await capture('failure').catch(() => {}); }
  finally {
    if (releasePlan) releasePlan();
    if (browser) await browser.close(); if (server) await server.close();
    const filename = path.join(lab, 'report.json'); fs.writeFileSync(filename, JSON.stringify(report, null, 2));
    console.log(JSON.stringify({ ok: report.ok, browser: report.browser, checks: report.checks, report: filename, error: report.error }, null, 2));
    if (!report.ok) process.exitCode = 1;
  }
}
run().catch(error => { console.error(error); process.exitCode = 1; });
